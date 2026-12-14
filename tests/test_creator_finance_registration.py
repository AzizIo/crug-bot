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
    assert settings.get("CREATOR_PAYOUT_MODE") == "manual"
    assert settings.get("CREATOR_EARNINGS_ENABLED") in {"true", "1", "yes", "on"}
    assert settings.get("CREATOR_PAYOUT_MIN_STARS") == "200"


def test_finance_screen_shows_actual_stored_cc_distribution():
    from app.handlers.creator_finance import render_finance_screen
    from app.services.creator_earnings import (
        CreatorEarningsReport,
        EarningsHistoryPage,
        PurchaseTotals,
    )
    from app.services.creator_revenue import CreatorStarsBalance

    report = CreatorEarningsReport(
        creator_user_id=10,
        approved_circles=2,
        approval_bonus_count=1,
        approval_bonus_cc=6,
        bundle_sales=PurchaseTotals(
            count=3,
            gross_cc=300,
            platform_commission_cc=180,
            creator_share_cc=120,
        ),
        contact_openings=PurchaseTotals(
            count=2,
            gross_cc=100,
            platform_commission_cc=60,
            creator_share_cc=40,
        ),
        regular_balance_cc=50,
        legacy_vc_balance=25,
        payouts_enabled=False,
    )
    page = EarningsHistoryPage(items=(), offset=0, limit=10, has_next=False)

    screen = render_finance_screen(
        report,
        page,
        CreatorStarsBalance(),
        transfers_enabled=False,
    )

    assert "Доля автора по сохранённым полям: 120 CC" in screen
    assert "комиссия платформы: 180 CC" in screen
    assert "Доля автора по сохранённым полям: 40 CC" in screen
    assert "комиссия платформы: 60 CC" in screen
    assert "Оборот CC — сумма покупок, а не заработок автора" in screen
    assert "CC</b> — внутренняя валюта" in screen
    assert "Stars</b> — отдельный доход автора" in screen
    assert "25 VC" not in screen
    assert "Старый баланс" not in screen


def test_creator_payout_documentation_matches_current_safe_policy():
    detailed = (ROOT / "docs" / "creator-revenue-stars.md").read_text(encoding="utf-8")
    summary = (ROOT / "docs" / "creator-payouts.md").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "Minimum withdrawal: **200 Stars**" in detailed
    assert "withdrawals from **200 to 50,000 Stars**" in summary
    assert "no 21-day maturity hold" in detailed
    assert "CREATOR_PAYOUTS_ENABLED=false" in detailed
    assert "CREATOR_PAYOUTS_ENABLED=false" in env_example
    assert "CREATOR_PAYOUT_MIN_STARS=200" in env_example
    assert "minimum: 50 Stars" not in detailed.lower()
    assert "CREATOR_PAYOUTS_ENABLED=true" in detailed
    assert "CREATOR_PAYOUT_MODE=tgsuperstars" in detailed
    assert "Do not change to that mode until the account and supplier balance have been checked." in detailed
    assert "CREATOR_EARNINGS_HOLD_DAYS=21" not in detailed
    assert "checked-in example enables the feature flags" not in summary


def test_payout_cost_comparison_distinguishes_supplier_stars_from_ton_wallets():
    comparison = (
        ROOT / "docs" / "creator-payout-cost-comparison.md"
    ).read_text(encoding="utf-8")
    safe_docs = (
        ROOT / "docs" / "creator-payouts.md"
    ).read_text(encoding="utf-8")

    assert "Research snapshot: 13 December 2026" in comparison
    assert "Minimum bot/channel Stars withdrawal: **1,000 Stars**" in comparison
    assert "minimum is **200 Stars**" in comparison
    assert "0.00039 TON" in comparison
    assert "0.001 USDt" in comparison
    assert "No adapter or wallet custody" in comparison
    assert "CREATOR_PAYOUTS_ENABLED=false" in comparison
    assert "creator-payout-cost-comparison.md" in safe_docs
    assert "No payout threshold, share percentage, conversion rate or existing balance is" in comparison

