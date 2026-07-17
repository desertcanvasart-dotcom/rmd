from __future__ import annotations

import re


def normalize_question(question: str) -> str:
    """Return a stable, human-readable identity for recurring questions."""
    return re.sub(r"[^a-z0-9]+", " ", question.lower()).strip()


def question_family(mode: str, question: str) -> str:
    """Classify a question into a small, deterministic product-coverage family."""
    q = normalize_question(question)

    if any(term in q for term in ("forecast", "predict", "next year", "future", "projection", "budget")):
        return "forecasting_and_planning"

    if mode == "budget":
        families = [
            ("budget_adverse", ("overspend", "over budget", "adverse variance", "revenue shortfall", "behind budget")),
            ("budget_utilization", ("budget utilization", "budget used", "budget attainment")),
            ("budget_variance", ("budget variance", "actual versus budget", "actual vs budget", "variance")),
            ("budget_forecast", ("forecast gap", "actual versus forecast", "actual vs forecast")),
            ("budget_commitments", ("commitment", "committed spend", "committed cost")),
            ("budget_prior_year", ("prior year", "last year", "year over year", "year on year")),
            ("budget_actual", ("actual amount", "actual spend", "actual revenue", "actuals")),
        ]
        default = "other_budget"
    elif mode == "loyalty":
        families = [
            ("loyalty_repeat", ("repeat rate", "repeat customer", "returning customer", "repeat booking")),
            ("loyalty_active", ("active customer", "active share", "engaged customer")),
            ("loyalty_risk", ("at risk", "dormant", "inactive", "churn risk")),
            ("loyalty_value", ("revenue per customer", "customer value", "customer revenue")),
            ("loyalty_profit", ("profit per customer", "customer profit", "profit margin")),
            ("loyalty_frequency", ("average bookings", "bookings per customer", "booking frequency")),
            ("loyalty_cancellation", ("cancellation rate", "cancel rate")),
            ("loyalty_points", ("redemption rate", "points redeemed", "points utilization")),
        ]
        default = "other_loyalty"
    elif mode == "reputation":
        families = [
            ("reputation_nps", ("net promoter", "nps", "recommendation score")),
            ("reputation_negative", ("negative review", "bad review", "detractor", "complaint count")),
            ("reputation_positive", ("positive review", "positive rate", "good review")),
            ("reputation_rating", ("average rating", "rating", "review score", "star")),
            ("reputation_response", ("response time", "reply time", "response rate", "reviews answered")),
            ("reputation_recovery", ("resolution rate", "recovery rate", "issues resolved", "refund")),
            ("reputation_loyalty", ("repeat customer", "returning customer", "loyal customer")),
            ("reputation_volume", ("review count", "number of reviews", "survey responses")),
        ]
        default = "other_reputation"
    elif mode == "banking":
        families = [
            ("banking_inflows", ("cash inflow", "money in", "cash received", "deposit")),
            ("banking_outflows", ("cash outflow", "money out", "spending", "expense", "largest payment")),
            ("banking_net_movement", ("net cash", "net movement", "cash movement")),
            ("banking_balance", ("ending balance", "latest balance", "current balance", "average balance", "lowest balance")),
            ("banking_overdraft", ("overdraft", "overdrawn", "negative balance")),
            ("banking_fees", ("bank fee", "bank charge", "charges")),
        ]
        default = "other_banking"
    elif mode == "payments":
        families = [
            ("payments_overdue", ("overdue", "past due", "late payment")),
            ("payments_outstanding", ("outstanding", "unpaid", "balance due", "receivable")),
            ("payments_collection_rate", ("collection rate", "cash conversion", "collected percentage")),
            ("payments_collection_speed", ("collection time", "days to collect", "payment delay")),
            ("payments_deposits", ("deposit gap", "deposit shortfall", "missing deposit")),
            ("payments_refunds", ("refund", "refunded")),
            ("payments_collected", ("cash collected", "amount paid", "payments received")),
            ("payments_invoiced", ("invoiced", "billed", "invoice amount")),
        ]
        default = "other_payments"
    elif mode == "pricing":
        families = [
            ("pricing_realization", ("price realization", "realisation", "list price captured")),
            ("pricing_leakage", ("pricing leakage", "revenue leakage", "discount amount", "markdown amount")),
            ("pricing_discount", ("discount", "markdown")),
            ("pricing_average_price", ("average selling price", "realized price", "average price")),
            ("pricing_yield", ("yield", "revenue per capacity")),
            ("pricing_competition", ("competitor", "underpriced", "overpriced", "price gap")),
            ("pricing_margin", ("margin", "contribution", "profitability")),
            ("pricing_cancellation", ("cancellation", "cancelled", "canceled")),
            ("pricing_lead_time", ("lead time", "days before", "advance purchase")),
            ("pricing_revenue", ("revenue", "sales value")),
        ]
        default = "other_pricing"
    elif mode == "inventory":
        families = (
            ("inventory_utilization", ("utilization", "occupancy", "sell through", "used capacity")),
            ("inventory_availability", ("available", "unsold", "unused", "remaining capacity", "open units")),
            ("inventory_expiry", ("expired", "spoilage", "wasted capacity", "lost units")),
            ("inventory_overbooking", ("overbook", "oversold")),
            ("inventory_release", ("release deadline", "due for release", "release risk", "return to supplier")),
            ("inventory_commitments", ("commitment", "guarantee cost", "contracted cost")),
            ("inventory_contribution", ("margin", "contribution", "revenue less commitment")),
            ("inventory_revenue", ("revenue", "sales value")),
            ("inventory_pricing", ("average price", "selling price", "price per unit")),
            ("inventory_volume", ("booked units", "sold units", "total capacity", "allotment size")),
        )
        default = "other_inventory"
    elif mode == "workforce":
        families = (
            ("workforce_headcount", ("headcount", "how many employees", "employee count", "active employees", "staff count", "team size", "workforce size")),
            ("workforce_turnover", ("turnover", "attrition", "churn", "retention", "leaver")),
            ("workforce_cost", ("salary", "payroll", "workforce cost", "staff cost", "employee cost")),
            ("workforce_capacity", ("fte", "full time equivalent")),
            ("workforce_attendance", ("absence", "absenteeism", "sick days")),
            ("workforce_overtime", ("overtime", "extra hours")),
            ("workforce_performance", ("performance", "appraisal", "best performing")),
            ("workforce_engagement", ("engagement", "employee survey", "morale")),
            ("workforce_learning", ("training", "learning", "development hours")),
            ("workforce_productivity", ("revenue per employee", "productivity", "revenue supported")),
            ("workforce_tenure", ("tenure", "time to exit", "length of service")),
        )
        default = "other_workforce"
    elif mode == "supplier":
        families = (
            ("supplier_spend", ("supplier spend", "supplier cost", "purchase amount", "vendor spend")),
            ("supplier_concentration", ("concentration", "concentrated", "dependent", "dependency", "top supplier share")),
            ("supplier_payments", ("outstanding", "unpaid", "overdue", "still owe")),
            ("supplier_delivery", ("on time", "delivery reliability", "late delivery")),
            ("supplier_failures", ("service failure", "supplier failure", "incident rate")),
            ("supplier_quality", ("supplier quality", "supplier score", "rating")),
            ("supplier_margin", ("margin", "revenue less supplier cost", "contribution")),
            ("supplier_unit_cost", ("cost per", "unit cost")),
            ("supplier_cancellations", ("supplier cancellation", "cancelled units")),
        )
        default = "other_supplier"
    elif mode == "service":
        families = (
            ("service_volume", ("ticket", "complaint", "case volume")),
            ("service_backlog", ("open ticket", "backlog", "still open")),
            ("resolution_performance", ("resolution time", "time to resolve", "resolution rate")),
            ("response_performance", ("first response", "response time")),
            ("customer_satisfaction", ("satisfaction", "csat", "rating")),
            ("refund_and_compensation", ("refund", "compensation", "service recovery")),
            ("repeat_contact", ("reopen", "repeat contact")),
            ("service_issue_analysis", ("issue category", "complaint reason", "problem")),
            ("service_agent_performance", ("service agent", "advisor", "assignee")),
        )
        default = "other_service"
    elif mode == "marketing":
        families = (
            ("return_on_ad_spend", ("roas", "return on ad spend", "advertising return")),
            ("lead_acquisition_cost", ("cost per lead", "cpl", "lead acquisition")),
            ("booking_acquisition_cost", ("cost per booking", "cost per acquisition", "cpa", "customer acquisition")),
            ("funnel_conversion", ("lead to booking", "lead conversion", "booking conversion", "click through", "ctr")),
            ("campaign_performance", ("campaign", "promotion", "creative")),
            ("channel_performance", ("channel", "platform", "source")),
            ("marketing_revenue", ("attributed revenue", "revenue", "sales value")),
            ("marketing_spend", ("spend", "media cost", "marketing cost", "budget")),
            ("destination_demand", ("destination", "package", "product")),
        )
        default = "other_marketing"
    elif mode == "crm":
        families = (
            ("lead_conversion", ("conversion", "win rate", "converted")),
            ("pipeline_value", ("pipeline value", "forecast value", "expected value", "pipeline worth")),
            ("lost_lead_analysis", ("lost reason", "loss reason", "why leads", "leads lost")),
            ("sales_cycle", ("sales cycle", "time to close", "days to close")),
            ("channel_performance", ("lead source", "channel", "source performance")),
            ("salesperson_performance", ("salesperson", "sales rep", "agent performance")),
            ("pipeline_stage", ("stage", "pipeline", "funnel")),
            ("customer_and_market", ("customer", "market", "destination")),
        )
        default = "other_crm"
    elif mode == "financial":
        families = (
            ("revenue_drivers_and_durability", ("recurring", "one time", "one off revenue", "volume", "price", "new customer", "customer concentration", "revenue concentration")),
            ("benchmarks_and_peers", ("benchmark", "industry peer", "competitor", "peer comparison")),
            ("disclosures_and_accounting_quality", ("accounting policy", "reclassification", "related party", "goodwill", "intangible", "unusual item", "one off item")),
            ("debt_and_leverage", ("debt", "interest coverage", "ebitda", "leverage", "financing")),
            ("liquidity", ("current ratio", "quick ratio", "liquid asset", "near term obligation", "short term obligation")),
            ("working_capital", ("inventory", "receivable", "payable", "cash conversion cycle", "working capital", "collection")),
            ("cash_flow_and_conversion", ("cash flow", "cashflow", "cash conversion", "turning into cash", "cash generation")),
            ("cost_structure", ("cost line", "overhead", "sg a", "sga", "expense", "cost structure", "map to revenue")),
            ("reconciliation_and_data_quality", ("reconcile", "three statements", "balance sheet balance", "contradict", "data quality")),
            ("diagnostic_synthesis", ("main constraint", "demand margin or cash", "structural", "operational", "unlock", "hindering")),
            ("profitability_and_margins", ("profit", "margin", "revenue growth", "making money", "income")),
        )
        default = "other_financial"
    else:
        families = (
            ("customer_and_revenue_concentration", ("customer concentration", "revenue concentration", "top customer", "client concentration")),
            ("revenue_drivers_and_durability", ("recurring", "one time", "one off", "volume", "price", "new customer", "revenue driver")),
            ("financial_diagnostics", ("cash flow", "cashflow", "debt", "balance sheet", "gross margin", "operating profit", "net income")),
            ("cost_and_supplier_analysis", ("supplier", "cost", "expense", "commission", "fee")),
            ("salesperson_performance", ("salesperson", "sales person", "sales rep", "agent performance")),
            ("channel_performance", ("lead source", "channel", "marketing", "google ads", "meta ads", "referral")),
            ("package_performance", ("package", "tour", "destination", "product")),
            ("booking_status_and_cancellations", ("cancel", "booking status", "confirmed", "pending", "deposit")),
            ("time_trends_and_seasonality", ("trend", "month", "season", "year over year", "monthly", "date")),
        )
        default = "other_travel"

    for family, terms in families:
        if any(term in q for term in terms):
            return family
    return default
