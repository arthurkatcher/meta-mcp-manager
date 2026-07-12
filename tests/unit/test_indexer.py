from meta_manager.catalog.indexer import ToolIndexer
from meta_manager.catalog.store import ToolRow


def test_bm25_finds_multiply():
    tools = [
        ToolRow("math/add", "math", "add", "Add two numbers integers", {}),
        ToolRow("math/multiply", "math", "multiply", "Multiply two numbers product", {}),
        ToolRow("echo/echo", "echo", "echo", "Echo a message back", {}),
    ]
    idx = ToolIndexer()
    idx.rebuild(tools)
    hits = idx.search("multiply numbers", top_k=3)
    assert hits
    assert hits[0].tool_id == "math/multiply"
