from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from fastapi.testclient import TestClient
from literegistry.services.search_server import SearchRequest, SearchServerConfig

from drtulu2.services.terminal_app import create_terminal_app
from drtulu2.services.web_search import WebSearchServer, YouWebSearchServer


class LiveWebTest(IsolatedAsyncioTestCase):
    async def test_serper_filter_and_raw_reader(self):
        visits = []
        raw = "Title: Test\nURL Source: https://example.org/page\nPublished Time: 2026-02-15\n\nMarkdown Content:\n# Body"
        warning = "Title: Example\nWarning: CAPTCHA required\n\nMarkdown Content:\n"

        async def query(req):
            return web.json_response({"organic": [{"link": "https://google.com/goto/"}],
                                      "answerBox": {"link": "https://hf.co/a", "answer": "hidden"}})
        async def resolve(req):
            return web.json_response({"organic": [{"link": "https://www.huggingface.co/x"},
                                                  {"link": "https://example.org/page"}]})
        async def reader(req):
            visits.append(req.path)
            self.assertEqual(req.headers["Authorization"], "Bearer test")
            self.assertNotIn("X-Return-Format", req.headers)
            self.assertNotEqual(req.headers.get("Accept"), "application/json")
            if req.path.endswith("/captcha"):
                return web.Response(text=warning)
            return web.Response(text=raw.replace("https://example.org/page", "https://cdn.hf.co/page")
                                if req.path.endswith("/redirect") else raw)
        upstream = web.Application()
        upstream.router.add_post("/search", query)
        upstream.router.add_post("/resolve", resolve)
        upstream.router.add_get("/reader/{url:.*}", reader)
        with TemporaryDirectory() as tmp:
            async with TestServer(upstream) as server, ClientSession() as session:
                config = SearchServerConfig(registry=f"sqlite://{tmp}/registry.db", cache_ttl=0,
                                            search_api_url=str(server.make_url("/search")),
                                            fetch_api_url=str(server.make_url("/reader")), jina_api_key="test")
                worker = WebSearchServer(config)
                worker.session = session
                result = await worker.execute(SearchRequest(mode="query", query="test"))
                self.assertEqual(result.data, {"organic": [{"link": "https://example.org/page"}]})
                for url in ("https://hf.co/x", "https://www.huggingface.co/x", "https://example.org/redirect"):
                    response = await worker.execute(SearchRequest(mode="url", url=url))
                    self.assertFalse(response.success)
                    self.assertIsNone(response.data)
                response = await worker.execute(SearchRequest(mode="url", url="https://example.org/page"))
                self.assertEqual(response.data["raw"], raw)
                self.assertEqual(response.data["content"], raw)
                with TestClient(create_terminal_app()) as terminal:
                    def browse(content, command):
                        result = terminal.post("/terminal", json={"contents": content, "command": command})
                        result.raise_for_status()
                        return result.json()["stdout"]

                    self.assertEqual(browse(response.data["content"], "cat"), raw)
                    self.assertEqual(browse(response.data["content"], "grep 'Published Time'"),
                                     "Published Time: 2026-02-15\n")
                    captcha = await worker.execute(SearchRequest(mode="url", url="https://example.org/captcha"))
                    self.assertEqual(browse(captcha.data["content"], "cat"), warning)
                self.assertEqual(len(visits), 3)


    async def test_you_search_and_extract(self):
        seen = []

        async def search(req):
            seen.append(("search", req.query.get("query"), req.query.get("count"), req.headers.get("X-API-Key"),
                         req.headers.get("User-Agent")))
            return web.json_response({"results": {"web": [
                {"url": "https://example.org/page", "title": "Example", "description": "short",
                 "snippets": ["first", "second"], "page_age": "2026-09-27T00:00:00"},
                {"url": "https://hf.co/a", "title": "Hidden", "snippets": ["hidden"]},
                {"url": "https://www.huggingface.co/x", "title": "Hidden too", "snippets": ["hidden"]}]}})

        async def extract(req):
            body = await req.json()
            seen.append(("extract", body["url"], req.headers.get("X-API-Key")))
            if body["url"].endswith("/missing"):
                return web.json_response({"error": {"code": "not_found"}}, status=404)
            resolved = "https://cdn.hf.co/page" if body["url"].endswith("/redirect") else body["url"]
            return web.json_response({"url": resolved, "title": "Example", "contents": {"full_page": {"markdown": "# Body"}}})

        upstream = web.Application()
        upstream.router.add_get("/search", search)
        upstream.router.add_post("/extract", extract)
        with TemporaryDirectory() as tmp:
            async with TestServer(upstream) as server, ClientSession() as session:
                config = SearchServerConfig(registry=f"sqlite://{tmp}/registry.db", cache_ttl=0,
                                            search_api_url=str(server.make_url("/search")),
                                            fetch_api_url=str(server.make_url("/extract")),
                                            upstream_headers={"X-API-Key": "test", "User-Agent": "ua-test"})
                worker = YouWebSearchServer(config)
                worker.session = session
                result = await worker.execute(SearchRequest(mode="query", query="test", num_results=5))
                self.assertEqual(result.data, {"organic": [{"title": "Example", "link": "https://example.org/page",
                                                            "snippet": "first second", "date": "2026-09-27T00:00:00"}]})
                self.assertEqual(seen[0], ("search", "test", "5", "test", "ua-test"))
                for url in ("https://hf.co/x", "https://example.org/redirect"):
                    response = await worker.execute(SearchRequest(mode="url", url=url))
                    self.assertFalse(response.success)
                    self.assertIsNone(response.data)
                response = await worker.execute(SearchRequest(mode="url", url="https://example.org/missing"))
                self.assertFalse(response.success)
                self.assertEqual(response.upstream_status, 404)
                response = await worker.execute(SearchRequest(mode="url", url="https://example.org/page"))
                self.assertEqual(response.data["content"], "# Body")
                self.assertEqual(response.data["title"], "Example")
                self.assertEqual(response.data["url"], "https://example.org/page")
                # hf.co is refused before any upstream call.
                self.assertEqual([entry[1] for entry in seen if entry[0] == "extract"],
                                 ["https://example.org/redirect", "https://example.org/missing", "https://example.org/page"])
