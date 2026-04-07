"""
Snowflake BC → VPS Private Sharing: Cost Calculator & Dashboard
================================================================
Runs locally with: streamlit run streamlit_app.py
Also works inside Snowflake (Streamlit in Snowflake) with minor adaptation.
"""

import streamlit as st
import plotly.graph_objects as go
import plotly.express as px
import pandas as pd

from cost_calculator import (
    TableProfile,
    CostInputs,
    CostEstimate,
    calculate,
    CREDIT_RATES,
)

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="BC → VPS Sharing Cost Calculator",
    page_icon="❄️",
    layout="wide",
)

st.title("Snowflake Private Sharing: BC → VPS")
st.caption("Cost calculator, latency estimator, and architecture guide")

# ---------------------------------------------------------------------------
# Sidebar — inputs
# ---------------------------------------------------------------------------
st.sidebar.header("Table Profile")

rows = st.sidebar.number_input(
    "Row count", min_value=1_000, max_value=10_000_000_000,
    value=80_000_000, step=1_000_000, format="%d",
)
columns = st.sidebar.number_input(
    "Column count", min_value=1, max_value=10_000,
    value=2_500, step=100,
)
avg_bytes = st.sidebar.slider(
    "Avg bytes per cell (uncompressed)", 5, 500, 50,
    help="Typical: 8 for int, 20 for varchar(50), 100+ for large text/JSON",
)
compression = st.sidebar.slider(
    "Compression ratio", 1.0, 10.0, 4.0, 0.5,
    help="Snowflake typically achieves 3x-5x compression",
)
change_rate = st.sidebar.slider(
    "Daily change rate (%)", 0.1, 100.0, 5.0, 0.1,
    help="% of rows that change per day",
)

st.sidebar.header("Replication Config")

refresh_minutes = st.sidebar.select_slider(
    "Refresh interval (minutes)",
    options=[10, 15, 30, 60, 120, 240, 360, 720, 1440],
    value=60,
)

edition = st.sidebar.selectbox(
    "Provider edition",
    options=list(CREDIT_RATES.keys()),
    index=2,  # business_critical
    format_func=lambda x: x.replace("_", " ").title(),
)

credit_rate = st.sidebar.number_input(
    "Credit rate override ($/credit, 0 = use list price)",
    min_value=0.0, max_value=20.0, value=0.0, step=0.25,
)

capacity_pricing = st.sidebar.checkbox(
    "Capacity storage pricing ($23/TB vs $40/TB)", value=False,
)

st.sidebar.header("Network Topology")

same_region = st.sidebar.checkbox("Same region", value=True)
same_cloud = st.sidebar.checkbox("Same cloud provider", value=True)

st.sidebar.header("Security")

tss_enabled = st.sidebar.checkbox("TSS/CMK enabled", value=True)
kms_calls = st.sidebar.number_input(
    "Estimated KMS API calls/day", 1000, 100_000, 5_000, 1000,
)

st.sidebar.header("ETL Comparison")

load_credits = st.sidebar.number_input(
    "Daily ETL load/merge credits", 1.0, 10_000.0, 100.0, 10.0,
    help="Your daily credits for loading/merging this table",
)

# ---------------------------------------------------------------------------
# Calculate
# ---------------------------------------------------------------------------
table = TableProfile(
    row_count=rows,
    column_count=columns,
    avg_bytes_per_column=avg_bytes,
    compression_ratio=compression,
    daily_change_rate_pct=change_rate,
)

inputs = CostInputs(
    table=table,
    provider_edition=edition,
    credit_rate_override=credit_rate if credit_rate > 0 else None,
    capacity_pricing=capacity_pricing,
    refresh_interval_minutes=refresh_minutes,
    same_region=same_region,
    same_cloud=same_cloud,
    tss_enabled=tss_enabled,
    estimated_kms_calls_per_day=kms_calls,
    load_merge_credits_per_day=load_credits,
)

est = calculate(inputs)

# ---------------------------------------------------------------------------
# Layout — metrics row
# ---------------------------------------------------------------------------
st.markdown("---")

col1, col2, col3, col4 = st.columns(4)

col1.metric("Compressed Size", f"{est.compressed_size_tb:.2f} TB")
col2.metric("Monthly Total", f"${est.monthly_total_usd:,.0f}")
col3.metric("Repl % of ETL", f"{est.replication_pct_of_load:.1f}%")
col4.metric("Initial Sync", f"{est.initial_sync_hours_low:.1f}–{est.initial_sync_hours_high:.1f} hrs")

# ---------------------------------------------------------------------------
# Tab layout
# ---------------------------------------------------------------------------
tab_cost, tab_latency, tab_arch, tab_tss, tab_compare = st.tabs([
    "Cost Breakdown",
    "Latency Analysis",
    "Architecture",
    "TSS/CMK Checklist",
    "Edition Comparison",
])

# ---- Cost Breakdown tab ----
with tab_cost:
    left, right = st.columns(2)

    with left:
        st.subheader("Monthly Cost Breakdown")
        cost_data = pd.DataFrame({
            "Component": [
                "Replication Compute",
                "SSA Storage",
                "Data Transfer",
                "TSS/CMK (KMS)",
            ],
            "USD": [
                est.monthly_replication_usd,
                est.monthly_storage_usd,
                est.monthly_transfer_usd,
                est.monthly_tss_kms_usd,
            ],
        })
        fig_pie = px.pie(
            cost_data, values="USD", names="Component",
            color_discrete_sequence=px.colors.qualitative.Set2,
        )
        fig_pie.update_traces(textinfo="label+percent+value", texttemplate="%{label}<br>$%{value:,.0f}<br>%{percent}")
        fig_pie.update_layout(margin=dict(t=20, b=20, l=20, r=20))
        st.plotly_chart(fig_pie, use_container_width=True)

    with right:
        st.subheader("Monthly Cost Summary")
        st.dataframe(
            cost_data.style.format({"USD": "${:,.2f}"}),
            use_container_width=True,
            hide_index=True,
        )
        st.metric("Total Monthly", f"${est.monthly_total_usd:,.2f}")
        st.metric("Total Annual (est)", f"${est.monthly_total_usd * 12:,.0f}")

    st.subheader("Initial Replication Cost (One-Time)")
    init_col1, init_col2, init_col3 = st.columns(3)
    init_col1.metric("Compute", f"${est.initial_replication_usd:,.2f}")
    init_col2.metric("Transfer", f"${est.initial_transfer_usd:,.2f}")
    init_col3.metric("Total Initial", f"${est.initial_total_usd:,.2f}")

    st.subheader("12-Month Cost Projection")
    months = list(range(1, 13))
    cumulative = [est.initial_total_usd + est.monthly_total_usd * m for m in months]
    monthly_only = [est.monthly_total_usd] * 12

    fig_trend = go.Figure()
    fig_trend.add_trace(go.Bar(
        x=months, y=monthly_only, name="Monthly Cost",
        marker_color="#29b5e8",
    ))
    fig_trend.add_trace(go.Scatter(
        x=months, y=cumulative, name="Cumulative",
        mode="lines+markers", marker_color="#ff6f61",
    ))
    fig_trend.update_layout(
        xaxis_title="Month",
        yaxis_title="USD",
        yaxis_tickformat="$,.0f",
        margin=dict(t=30, b=30),
        legend=dict(orientation="h", yanchor="bottom", y=1.02),
    )
    st.plotly_chart(fig_trend, use_container_width=True)

# ---- Latency tab ----
with tab_latency:
    st.subheader("Replication Latency Estimates")

    lat_col1, lat_col2 = st.columns(2)
    with lat_col1:
        st.markdown("### Initial Sync")
        st.markdown(f"""
        | Metric | Value |
        |--------|-------|
        | Compressed data | {est.compressed_size_tb:.2f} TB |
        | Estimated time | **{est.initial_sync_hours_low:.1f} – {est.initial_sync_hours_high:.1f} hours** |
        | Throughput assumption | 0.5 – 2 TB/hour |
        """)

    with lat_col2:
        st.markdown("### Incremental Refresh")
        change_tb = est.compressed_size_tb * (change_rate / 100.0)
        per_refresh_tb = change_tb / max(est.refreshes_per_day, 1)
        st.markdown(f"""
        | Metric | Value |
        |--------|-------|
        | Daily change volume | {change_tb * 1024:.0f} GB |
        | Per-refresh volume | {per_refresh_tb * 1024:.1f} GB |
        | Refresh interval | {refresh_minutes} min |
        | Estimated latency | **{est.incremental_sync_minutes_low:.0f} – {est.incremental_sync_minutes_high:.0f} min** |
        """)

    st.subheader("Latency vs Refresh Frequency")
    freq_options = [10, 15, 30, 60, 120, 240, 720, 1440]
    latency_data = []
    for freq in freq_options:
        rpd = max(1, 1440 // freq)
        per_ref = change_tb / rpd
        low_min = max(per_ref * 30 * 1024, 1)  # scale to GB-level
        high_min = max(per_ref * 120 * 1024, 2)
        latency_data.append({
            "Refresh (min)": freq,
            "Refreshes/day": rpd,
            "Per-refresh (GB)": per_ref * 1024,
            "Latency Low (min)": low_min,
            "Latency High (min)": high_min,
        })
    lat_df = pd.DataFrame(latency_data)

    fig_lat = go.Figure()
    fig_lat.add_trace(go.Scatter(
        x=lat_df["Refresh (min)"], y=lat_df["Latency Low (min)"],
        name="Low estimate", mode="lines+markers",
    ))
    fig_lat.add_trace(go.Scatter(
        x=lat_df["Refresh (min)"], y=lat_df["Latency High (min)"],
        name="High estimate", mode="lines+markers",
    ))
    fig_lat.update_layout(
        xaxis_title="Refresh Interval (minutes)",
        yaxis_title="Per-Refresh Latency (minutes)",
        margin=dict(t=30, b=30),
    )
    st.plotly_chart(fig_lat, use_container_width=True)

# ---- Architecture tab ----
with tab_arch:
    st.subheader("BC → VPS Sharing Architecture")
    st.markdown("""
    **Key point:** Even in the **same region**, sharing from Business Critical to VPS
    requires a dedicated **Secure Share Area (SSA)** because VPS operates in a completely
    isolated environment.

    ```
    ┌──────────────────────────────────────────────────────────┐
    │                     SAME REGION                          │
    │                                                          │
    │  ┌──────────────────┐   Replication   ┌──────────────┐   │
    │  │  BC Provider      │ ─────────────► │  SSA          │   │
    │  │  Account          │  (auto-        │  (Dedicated   │   │
    │  │                   │   fulfillment) │   for VPS)    │   │
    │  │  ┌─────────────┐ │                │               │   │
    │  │  │ Source DB    │ │                │  ┌──────────┐ │   │
    │  │  │ 80M x 2500  │ │                │  │ Replica  │ │   │
    │  │  └─────────────┘ │                │  │ DB       │ │   │
    │  │                   │                │  └────┬─────┘ │   │
    │  │  [TSS/CMK]        │                │  [TSS/│CMK]   │   │
    │  └──────────────────┘                │       │       │   │
    │                                       └──────┼───────┘   │
    │                                              │           │
    │                                   Secure Share│           │
    │                                              │           │
    │                                       ┌──────▼───────┐   │
    │                                       │ VPS Consumer  │   │
    │                                       │ Account       │   │
    │                                       │ [Isolated]    │   │
    │                                       └──────────────┘   │
    └──────────────────────────────────────────────────────────┘
    ```
    """)

    st.markdown("### Why SSA is Created (Same Region)")
    st.markdown("""
    | Scenario | SSA? | Data Movement? |
    |----------|------|---------------|
    | BC → BC (same region) | No | No (zero-copy) |
    | **BC → VPS (same region)** | **Yes** | **Yes (replication)** |
    | BC → any (cross region) | Yes | Yes |
    """)

    st.markdown("""
    > *"For deployments such as Virtual Private Snowflake (VPS) and government-specific
    > Snowflake environments, there is a separate secure share area (SSA) for each
    > deployment."* — Snowflake Documentation
    """)

# ---- TSS/CMK Checklist tab ----
with tab_tss:
    st.subheader("TSS/CMK Enablement Checklist for SSA")

    st.markdown("TSS for SSA accounts is supported since **February 2026** (release 10.5).")

    steps = [
        ("List SSA accounts", "SHOW GLOBAL ACCOUNTS LIKE '%AUTO_FULFILLMENT_AREA%' IN ORGANIZATION;"),
        ("Get CMK info for SSA", "SELECT SYSTEM$GET_CMK_INFO('<SSA_ACCOUNT_NAME>');"),
        ("Generate cloud provider config", "SELECT SYSTEM$GET_CMK_CONFIG('<SSA_ACCOUNT_NAME>');"),
        ("Apply KMS policy on cloud provider", "Use output from step 3 to configure AWS KMS / Azure Key Vault / GCP KMS policy"),
        ("Verify connectivity", "SELECT SYSTEM$VERIFY_CMK_INFO('<SSA_ACCOUNT_NAME>');"),
        ("Activate TSS", "SELECT SYSTEM$ACTIVATE_CMK_INFO('<SSA_ACCOUNT_NAME>');"),
        ("Wait for rekeying confirmation", "Rekeying takes up to 24 hours. Wait for email confirmation before revoking old CMK."),
    ]

    for i, (title, sql) in enumerate(steps, 1):
        with st.expander(f"Step {i}: {title}"):
            st.code(sql, language="sql" if sql.startswith("S") or sql.startswith("U") else None)

    st.markdown("### Cost Impact of TSS/CMK")
    st.markdown(f"""
    | Component | Monthly Estimate |
    |-----------|-----------------|
    | KMS API calls | ${est.monthly_tss_kms_usd:.2f} |
    | Key rotation | Included in platform |
    | Periodic rekeying | Credits at 2x multiplier (if enabled) |
    """)

# ---- Edition Comparison tab ----
with tab_compare:
    st.subheader("Cost by Provider Edition")

    compare_data = []
    for ed, rate in CREDIT_RATES.items():
        temp_inputs = CostInputs(
            table=table,
            provider_edition=ed,
            capacity_pricing=capacity_pricing,
            refresh_interval_minutes=refresh_minutes,
            same_region=same_region,
            same_cloud=same_cloud,
            tss_enabled=tss_enabled,
            estimated_kms_calls_per_day=kms_calls,
            load_merge_credits_per_day=load_credits,
        )
        temp_est = calculate(temp_inputs)
        compare_data.append({
            "Edition": ed.replace("_", " ").title(),
            "Credit Rate": f"${rate:.2f}",
            "Monthly Replication": temp_est.monthly_replication_usd,
            "Monthly Storage": temp_est.monthly_storage_usd,
            "Monthly Total": temp_est.monthly_total_usd,
            "Annual Total": temp_est.monthly_total_usd * 12,
            "% of ETL": temp_est.replication_pct_of_load,
        })

    compare_df = pd.DataFrame(compare_data)

    fig_compare = px.bar(
        compare_df, x="Edition", y="Monthly Total",
        color="Edition",
        text_auto="$,.0f",
        color_discrete_sequence=px.colors.qualitative.Set2,
    )
    fig_compare.update_layout(
        yaxis_title="Monthly Cost (USD)",
        yaxis_tickformat="$,.0f",
        showlegend=False,
        margin=dict(t=30, b=30),
    )
    st.plotly_chart(fig_compare, use_container_width=True)

    st.dataframe(
        compare_df.style.format({
            "Monthly Replication": "${:,.0f}",
            "Monthly Storage": "${:,.0f}",
            "Monthly Total": "${:,.0f}",
            "Annual Total": "${:,.0f}",
            "% of ETL": "{:.1f}%",
        }),
        use_container_width=True,
        hide_index=True,
    )

# ---------------------------------------------------------------------------
# Footer
# ---------------------------------------------------------------------------
st.markdown("---")
st.caption(
    "Estimates are based on published Snowflake list pricing and empirical replication "
    "throughput observations. Actual costs depend on contracted rates, micro-partition "
    "distribution, change patterns, and Snowflake's internal optimization. "
    "Use ACCOUNT_USAGE views for actual cost tracking."
)
