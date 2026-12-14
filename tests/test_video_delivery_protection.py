import ast
from pathlib import Path


VIDEO_DELIVERY_METHODS = {
    "answer_video",
    "answer_video_note",
    "send_video",
    "send_video_note",
}


def test_every_outgoing_video_delivery_uses_protected_content():
    app_root = Path(__file__).resolve().parents[1] / "app"
    unprotected_calls = []

    for source_path in app_root.rglob("*.py"):
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in VIDEO_DELIVERY_METHODS:
                continue

            protected = any(
                keyword.arg == "protect_content"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
                for keyword in node.keywords
            )
            if not protected:
                relative_path = source_path.relative_to(app_root.parent)
                unprotected_calls.append(
                    f"{relative_path}:{node.lineno} ({node.func.attr})"
                )

    assert not unprotected_calls, (
        "Outgoing Telegram videos must set protect_content=True:\n"
        + "\n".join(unprotected_calls)
    )
