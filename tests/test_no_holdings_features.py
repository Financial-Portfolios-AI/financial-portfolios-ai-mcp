"""Guard: the holdings-fitted features must not come back.

The connector publishes the same model books to every subscriber. It takes no user holdings,
and nothing it serves or publishes may point at trading on them.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from financial_portfolios_ai_mcp.app import create_app
from financial_portfolios_ai_mcp.manifests import ENVIRONMENTS
from financial_portfolios_ai_mcp.server import mcp_server

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "financial_portfolios_ai_mcp"

BANNED = re.compile(
    r"rebalance_portfolio|open_rebalance_studio|get_rebalance_template|rebalance_advisor|drift_check"
    r"|rebalance:write|rebalance[ -]studio|rebalance-alert|drift-watch|/rebalance\b"
    r"|broker|\borders?\b(?! costs)|\b(my|your|their) (own )?(holdings|positions)\b",
    re.IGNORECASE,
)
# Ordinary English that the pattern would otherwise catch.
ALLOWED = re.compile(r"in (this|that|the) order|usual order", re.IGNORECASE)

FILES = [
    "claude_connector.json",
    "chatgpt_manifest.json",
    "gemini-extension.json",
    "server.json",
    "openapi.yaml",
    "src/financial_portfolios_ai_mcp/openapi.yaml",
    "GEMINI.md",
    "README.md",
    "scripts/build_chatgpt_plugin.py",
    "scripts/publish_marketplace.py",
    "scripts/smoke_test.py",
]


def _assert_clean(label: str, text: str) -> None:
    found = BANNED.search(ALLOWED.sub("", text))
    assert not found, f"{label}: {found.group(0)!r}"


@pytest.mark.parametrize("name", FILES)
def test_published_files_are_clean(name):
    _assert_clean(name, (ROOT / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", sorted((PACKAGE / "assets").glob("*.html")), ids=lambda p: p.name)
def test_app_pages_are_clean(path):
    _assert_clean(path.name, path.read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_served_tools_prompts_resources_and_instructions_are_clean():
    _assert_clean("instructions", mcp_server.instructions)
    for tool in await mcp_server.list_tools():
        _assert_clean(tool.name, json.dumps(tool.model_dump(mode="json")))
    for resource in await mcp_server.list_resources():
        _assert_clean(str(resource.uri), json.dumps(resource.model_dump(mode="json")))
    for prompt in await mcp_server.list_prompts():
        _assert_clean(prompt.name, json.dumps(prompt.model_dump(mode="json")))
        args = {a.name: "NVDA" if a.name == "ticker" else "" for a in prompt.arguments or []}
        rendered = await mcp_server.get_prompt(prompt.name, args)
        _assert_clean(prompt.name, rendered.messages[0].content.text)


def test_served_http_documents_are_clean():
    client = TestClient(create_app())
    for path in (
        "/",
        "/openapi.yaml",
        "/.well-known/oauth-protected-resource",
        "/mcp/manifests/claude_connector.json",
        "/mcp/manifests/chatgpt_manifest.json",
        "/mcp/manifests/gemini-extension.json",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        _assert_clean(path, response.text)


@pytest.mark.parametrize("env", sorted(ENVIRONMENTS))
def test_marketplace_publisher_output_is_clean(env):
    spec = importlib.util.spec_from_file_location("publisher", ROOT / "scripts" / "publish_marketplace.py")
    publisher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(publisher)
    origin = ENVIRONMENTS[env]
    _assert_clean("gemini-extension.json", publisher.gemini_manifest(origin, env))
    _assert_clean("GEMINI.md", publisher.gemini_context(origin, env))
