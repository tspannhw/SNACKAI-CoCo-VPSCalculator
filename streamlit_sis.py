"""
Snowflake BC → VPS Private Sharing: Cost Dashboard (Streamlit in Snowflake)
============================================================================
Deploy as a Streamlit in Snowflake (SiS) app. This version reads live data
from ACCOUNT_USAGE views and discovers SSA accounts via SQL.

Requires:
  - ACCOUNTADMIN or role with IMPORTED PRIVILEGES on SNOWFLAKE database
  - ORGADMIN for SSA discovery
"""

import streamlit as st
import plotly.graph_objects as go
import plotly.express as px
import pandas as pd

# Snowpark session — available automatically in SiS
from snowflake.snowpark.context import get_active_session

session = get_active_session()

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="BC → VPS Sharing Monitor",
    page_icon="❄️",
    layout="wide",
)

st.title("BC → VPS Private Sharing: Live Cost Monitor")
st.caption("Live data from ACCOUNT_USAGE views + cost calculator")

# ---------------------------------------------------------------------------
# Helper: run SQL and return pandas DataFrame
# ---------------------------------------------------------------------------
def run_query(sql: str) -> pd.DataFrame:
    try:
        return session.sql(sql).to_pandas()
    except Exception as e:
        st.warning(f"Query failed: {e}")
        return pd.DataFrame()


# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------
tab_live, tab_ssa, tab_calc, tab_tss = st.tabs([
    "Live Replication Costs",
    "SSA Discovery",
    "Cost Calculator",
    "TSS/CMK Status",
])

# ---- Live Replication Costs ----
with tab_live:
    st.subheader("Replication Usage (Last 30 Days)")

    days_back = st.slider("Look-back days", 7, 90, 30, key="repl_days")

    repl_df = run_query(f"""
        SELECT
            DATE_TRUNC('day', START_TIME) AS DAY,
            SUM(CREDITS_USED) AS CREDITS,
            SUM(BYTES_TRANSFERRED) / POWER(1024, 3) AS GB_TRANSFERRED
        FROM SNOWFLAKE.ACCOUNT_USAGE.REPLICATION_USAGE_HISTORY
        WHERE START_TIME > DATEADD('day', -{days_back}, CURRENT_TIMESTAMP())
        GROUP BY 1
        ORDER BY 1
    """)

    if not repl_df.empty:
        col1, col2 = st.columns(2)

        with col1:
            total_credits = repl_df["CREDITS"].sum()
            st.metric("Total Replication Credits", f"{total_credits:,.1f}")

            fig_credits = px.bar(
                repl_df, x="DAY", y="CREDITS",
                title="Daily Replication Credits",
                color_discrete_sequence=["#29b5e8"],
            )
            fig_credits.update_layout(
                xaxis_title="Date", yaxis_title="Credits",
                margin=dict(t=40, b=30),
            )
            st.plotly_chart(fig_credits, use_container_width=True)

        with col2:
            total_gb = repl_df["GB_TRANSFERRED"].sum()
            st.metric("Total Data Transferred", f"{total_gb:,.1f} GB")

            fig_xfer = px.bar(
                repl_df, x="DAY", y="GB_TRANSFERRED",
                title="Daily Data Transferred (GB)",
                color_discrete_sequence=["#ff6f61"],
            )
            fig_xfer.update_layout(
                xaxis_title="Date", yaxis_title="GB",
                margin=dict(t=40, b=30),
            )
            st.plotly_chart(fig_xfer, use_container_width=True)
    else:
        st.info("No replication usage data found. This may require ACCOUNTADMIN privileges.")

    st.subheader("Listing Auto-Fulfillment Refresh History")
    af_df = run_query(f"""
        SELECT *
        FROM SNOWFLAKE.ACCOUNT_USAGE.LISTING_AUTO_FULFILLMENT_REFRESH_DAILY
        WHERE DATE > DATEADD('day', -{days_back}, CURRENT_DATE())
        ORDER BY DATE DESC
        LIMIT 100
    """)
    if not af_df.empty:
        st.dataframe(af_df, use_container_width=True)
    else:
        st.info("No auto-fulfillment refresh data found.")

    st.subheader("Listing Auto-Fulfillment Storage")
    storage_df = run_query(f"""
        SELECT *
        FROM SNOWFLAKE.ACCOUNT_USAGE.LISTING_AUTO_FULFILLMENT_DATABASE_STORAGE_DAILY
        WHERE DATE > DATEADD('day', -{days_back}, CURRENT_DATE())
        ORDER BY DATE DESC
        LIMIT 100
    """)
    if not storage_df.empty:
        st.dataframe(storage_df, use_container_width=True)
    else:
        st.info("No auto-fulfillment storage data found.")


# ---- SSA Discovery ----
with tab_ssa:
    st.subheader("Secure Share Area (SSA) Accounts")
    st.markdown("""
    SSA accounts are auto-created when you share data with VPS consumers.
    Discovering them requires the **ORGADMIN** role.
    """)

    if st.button("Discover SSA Accounts"):
        ssa_df = run_query("""
            SHOW GLOBAL ACCOUNTS LIKE '%AUTO_FULFILLMENT_AREA%' IN ORGANIZATION
        """)
        if not ssa_df.empty:
            st.success(f"Found {len(ssa_df)} SSA account(s)")
            st.dataframe(ssa_df, use_container_width=True)
        else:
            st.warning(
                "No SSA accounts found. This requires ORGADMIN role "
                "and at least one active auto-fulfillment listing."
            )

    st.subheader("Organization Accounts Overview")
    if st.button("List All Org Accounts"):
        org_df = run_query("SHOW ACCOUNTS IN ORGANIZATION")
        if not org_df.empty:
            st.dataframe(org_df, use_container_width=True)


# ---- Cost Calculator (embedded) ----
with tab_calc:
    st.subheader("Replication Cost Calculator")

    calc_col1, calc_col2 = st.columns(2)

    with calc_col1:
        c_rows = st.number_input("Rows", 1_000, 10_000_000_000, 80_000_000, 1_000_000, key="c_rows")
        c_cols = st.number_input("Columns", 1, 10_000, 2_500, 100, key="c_cols")
        c_bytes = st.slider("Avg bytes/cell", 5, 500, 50, key="c_bytes")
        c_comp = st.slider("Compression ratio", 1.0, 10.0, 4.0, 0.5, key="c_comp")

    with calc_col2:
        c_change = st.slider("Daily change rate (%)", 0.1, 100.0, 5.0, 0.1, key="c_change")
        c_refresh = st.select_slider("Refresh (min)", [10, 15, 30, 60, 120, 240, 720, 1440], 60, key="c_ref")
        c_rate = st.number_input("Credit rate ($/credit)", 1.0, 15.0, 4.5, 0.25, key="c_rate")
        c_load = st.number_input("Daily ETL credits", 1.0, 10_000.0, 100.0, 10.0, key="c_load")

    # Inline calculation (no import needed for SiS — self-contained)
    import math

    raw_bytes = c_rows * c_cols * c_bytes
    uncomp_tb = raw_bytes / (1024 ** 4)
    comp_tb = uncomp_tb / c_comp

    base_cred_per_tb = 4.0
    init_credits = comp_tb * base_cred_per_tb * 2.35  # 2x compute + 0.35 cloud svc
    init_usd = init_credits * c_rate

    change_tb = comp_tb * (c_change / 100.0)
    rpd = max(1, 1440 // c_refresh)
    daily_credits = change_tb * base_cred_per_tb * 2.35 * math.sqrt(rpd)
    daily_usd = daily_credits * c_rate

    monthly_repl = daily_usd * 30
    monthly_storage = comp_tb * 40  # on-demand
    monthly_total = monthly_repl + monthly_storage

    repl_pct = (daily_credits / c_load * 100) if c_load > 0 else 0

    st.markdown("### Results")
    r1, r2, r3, r4 = st.columns(4)
    r1.metric("Compressed Size", f"{comp_tb:.2f} TB")
    r2.metric("Initial Cost", f"${init_usd:,.0f}")
    r3.metric("Monthly Total", f"${monthly_total:,.0f}")
    r4.metric("% of ETL", f"{repl_pct:.1f}%")

    # Breakdown
    calc_breakdown = pd.DataFrame({
        "Component": ["Replication Compute", "SSA Storage", "Total"],
        "Monthly USD": [monthly_repl, monthly_storage, monthly_total],
    })
    st.dataframe(
        calc_breakdown.style.format({"Monthly USD": "${:,.2f}"}),
        use_container_width=True, hide_index=True,
    )


# ---- TSS/CMK Status ----
with tab_tss:
    st.subheader("TSS/CMK Status Check")
    st.markdown("""
    Check Tri-Secret Secure status for your primary account and SSA accounts.
    Requires **ACCOUNTADMIN** or **ORGADMIN** role.
    """)

    if st.button("Check Primary Account TSS"):
        tss_df = run_query("SELECT SYSTEM$GET_CMK_INFO() AS CMK_INFO")
        if not tss_df.empty:
            st.json(tss_df.iloc[0]["CMK_INFO"])
        else:
            st.warning("Could not retrieve CMK info. Ensure TSS is configured.")

    ssa_name = st.text_input("SSA Account Name (from discovery)", placeholder="AUTO_FULFILLMENT_AREA$PUBLIC_AWS_US_EAST_1")
    if ssa_name and st.button("Check SSA TSS Status"):
        tss_ssa_df = run_query(f"SELECT SYSTEM$GET_CMK_INFO('{ssa_name}') AS CMK_INFO")
        if not tss_ssa_df.empty:
            st.json(tss_ssa_df.iloc[0]["CMK_INFO"])
        else:
            st.warning("Could not retrieve CMK info for SSA account.")

    st.markdown("### TSS Enablement Steps")
    st.markdown("""
    1. Register CMK on primary account (if not already done)
    2. Discover SSA accounts: `SHOW GLOBAL ACCOUNTS LIKE '%AUTO_FULFILLMENT_AREA%'`
    3. Get CMK config for SSA: `SYSTEM$GET_CMK_CONFIG('<SSA>')`
    4. Apply KMS policy on cloud provider
    5. Verify: `SYSTEM$VERIFY_CMK_INFO('<SSA>')`
    6. Activate: `SYSTEM$ACTIVATE_CMK_INFO('<SSA>')`
    7. Wait for rekeying confirmation email (up to 24 hours)
    """)


# ---------------------------------------------------------------------------
# Footer
# ---------------------------------------------------------------------------
st.markdown("---")
st.caption(
    "Live data sourced from SNOWFLAKE.ACCOUNT_USAGE views. "
    "Calculator estimates use published list pricing. "
    "Actual costs depend on contracted rates."
)
