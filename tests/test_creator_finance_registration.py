import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_creator_finance_router_is_registered_with_dispatcher():
    source = (ROOT / "app" / "__main__.py").read_text(encoding="utf-8")
    module = ast.parse(source)

    imported = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "app.handlers"
        and any(alias.name == "creator_finance_router" for alias in node.names)
        for node in ast.walk(module)
    )
    setup = next(
        node
        for node in ast.walk(module)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "setup_routers"
    )
    registered = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "dp"
        and node.func.attr == "include_routers"
        and any(
            isinstance(argument, ast.Name)
            and argument.id == "creator_finance_router"
            for argument in node.args
        )
        for node in ast.walk(setup)
    )

    assert imported, "creator_finance_router must be imported by the application"
    assert registered, "creator_finance_router must be attached to the dispatcher"


def test_example_environment_keeps_automatic_creator_payouts_disabled():
    env_path = ROOT / ".env.example"
    settings = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, value = line.split("=", 1)
        settings[key.strip()] = value.strip().lower()

    assert settings.get("CREATOR_PAYOUTS_ENABLED") in {"false", "0", "no", "off"}
    assert settings.get("CREATOR_PAYOUT_MIN_STARS") == "200"
