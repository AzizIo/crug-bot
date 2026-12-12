import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _load_main_ast():
    source = (ROOT / "app" / "__main__.py").read_text(encoding="utf-8")
    return ast.parse(source)


def test_creator_finance_router_is_registered_with_dispatcher():
    module = _load_main_ast()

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


def test_creator_payout_reconciliation_scheduler_is_started_and_cancelled():
    module = _load_main_ast()
    imported = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "app.services.creator_revenue"
        and any(
            alias.name == "run_creator_stars_payout_scheduler"
            for alias in node.names
        )
        for node in ast.walk(module)
    )
    main = next(
        node
        for node in ast.walk(module)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "main"
    )
    started = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "asyncio"
        and node.func.attr == "create_task"
        and any(
            isinstance(argument, ast.Call)
            and isinstance(argument.func, ast.Name)
            and argument.func.id == "run_creator_stars_payout_scheduler"
            for argument in node.args
        )
        for node in ast.walk(main)
    )
    cancelled = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "creator_payout_task"
        and node.func.attr == "cancel"
        for node in ast.walk(main)
    )

    assert imported, "the payout reconciliation scheduler must be imported"
    assert started, "the payout reconciliation scheduler must run with the app"
    assert cancelled, "the payout reconciliation scheduler must stop on shutdown"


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
