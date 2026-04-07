"""
Snowflake Replication Cost Calculator
=====================================
Estimates costs for private sharing from Business Critical to VPS
via auto-fulfillment with SSA (Secure Share Area).

Cost components:
  1. Compute (replication): 2x credit multiplier for serverless replication
  2. Cloud Services: 0.35x credit multiplier
  3. Data Transfer: $0/TB same-region same-cloud, ~$20/TB cross-region same-cloud
  4. SSA Storage: per-TB/month in the SSA account
  5. TSS/CMK: KMS API call costs (provider-side, cloud-provider billing)
"""

from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# Reference pricing (list / on-demand, USD) — actual rates vary by contract
# ---------------------------------------------------------------------------
CREDIT_RATES = {
    "standard":          2.50,
    "enterprise":        3.50,
    "business_critical": 4.50,
    "vps":               7.50,
}

STORAGE_RATE_PER_TB_MONTH = 40.0        # on-demand, US regions
STORAGE_RATE_CAPACITY_PER_TB_MONTH = 23.0  # capacity pricing

DATA_TRANSFER_SAME_REGION = 0.0         # $/TB
DATA_TRANSFER_CROSS_REGION_SAME_CLOUD = 20.0  # $/TB approx
DATA_TRANSFER_CROSS_CLOUD = 90.0        # $/TB approx

REPLICATION_COMPUTE_MULTIPLIER = 2.0    # serverless compute multiplier
REPLICATION_CLOUD_SVC_MULTIPLIER = 0.35 # cloud services multiplier

# Rough KMS API cost per 10k requests (AWS KMS example)
KMS_COST_PER_10K_REQUESTS = 0.03


@dataclass
class TableProfile:
    """Describes the table being shared."""
    row_count: int = 80_000_000
    column_count: int = 2_500
    avg_bytes_per_column: float = 50.0   # average uncompressed bytes per cell
    compression_ratio: float = 4.0       # Snowflake typically achieves 3x-5x
    daily_change_rate_pct: float = 5.0   # % of rows that change per day
    description: str = "Default 80M x 2500 table"


@dataclass
class CostInputs:
    """All tuneable parameters for the cost estimate."""
    table: TableProfile = field(default_factory=TableProfile)

    # Provider edition determines the credit rate charged for replication
    provider_edition: str = "business_critical"
    # Override credit rate (e.g. from contract); None = use list price
    credit_rate_override: Optional[float] = None

    # Storage pricing model
    capacity_pricing: bool = False

    # Replication schedule
    refresh_interval_minutes: int = 60   # how often data syncs to SSA
    refreshes_per_day: Optional[int] = None  # override; computed if None

    # Data transfer scenario
    same_region: bool = True
    same_cloud: bool = True

    # TSS / CMK
    tss_enabled: bool = True
    estimated_kms_calls_per_day: int = 5_000  # decrypt + generate calls

    # For "% of load compute" comparison
    load_merge_credits_per_day: float = 100.0  # credits your ETL uses daily


@dataclass
class CostEstimate:
    """Itemised cost estimate output."""
    # Sizes
    uncompressed_size_tb: float = 0.0
    compressed_size_tb: float = 0.0

    # Initial replication (one-time)
    initial_replication_credits: float = 0.0
    initial_replication_usd: float = 0.0
    initial_transfer_usd: float = 0.0
    initial_total_usd: float = 0.0

    # Ongoing daily
    daily_replication_credits: float = 0.0
    daily_replication_usd: float = 0.0
    daily_cloud_svc_credits: float = 0.0
    daily_cloud_svc_usd: float = 0.0
    daily_transfer_usd: float = 0.0
    daily_total_usd: float = 0.0

    # Monthly
    monthly_replication_usd: float = 0.0
    monthly_storage_usd: float = 0.0
    monthly_transfer_usd: float = 0.0
    monthly_tss_kms_usd: float = 0.0
    monthly_total_usd: float = 0.0

    # Comparison
    replication_pct_of_load: float = 0.0

    # Latency estimates
    initial_sync_hours_low: float = 0.0
    initial_sync_hours_high: float = 0.0
    incremental_sync_minutes_low: float = 0.0
    incremental_sync_minutes_high: float = 0.0

    # Metadata
    credit_rate_used: float = 0.0
    storage_rate_used: float = 0.0
    refreshes_per_day: int = 0


def estimate_table_size(table: TableProfile) -> tuple[float, float]:
    """Return (uncompressed_tb, compressed_tb)."""
    raw_bytes = table.row_count * table.column_count * table.avg_bytes_per_column
    uncompressed_tb = raw_bytes / (1024 ** 4)
    compressed_tb = uncompressed_tb / table.compression_ratio
    return uncompressed_tb, compressed_tb


def estimate_replication_credits(data_tb: float) -> tuple[float, float]:
    """
    Estimate credits for replicating `data_tb` of compressed data.

    Snowflake's serverless replication uses a 2x compute multiplier.
    Empirical observation: ~2-6 credits per TB for replication compute,
    but this varies heavily with micro-partition count and change complexity.
    We use a conservative model: 4 base credits/TB * 2x multiplier = 8 credits/TB.
    """
    base_credits_per_tb = 4.0
    compute_credits = data_tb * base_credits_per_tb * REPLICATION_COMPUTE_MULTIPLIER
    cloud_svc_credits = data_tb * base_credits_per_tb * REPLICATION_CLOUD_SVC_MULTIPLIER
    return compute_credits, cloud_svc_credits


def estimate_transfer_cost(data_tb: float, same_region: bool, same_cloud: bool) -> float:
    """Data transfer cost in USD."""
    if same_region and same_cloud:
        return data_tb * DATA_TRANSFER_SAME_REGION
    elif same_cloud:
        return data_tb * DATA_TRANSFER_CROSS_REGION_SAME_CLOUD
    else:
        return data_tb * DATA_TRANSFER_CROSS_CLOUD


def estimate_latency(compressed_tb: float, is_initial: bool) -> tuple[float, float]:
    """
    Rough latency estimate.

    Initial sync: ~0.5-2 hours per TB (depends on warehouse, network, micro-partitions).
    Incremental: minutes, proportional to change volume.
    """
    if is_initial:
        low_hours = compressed_tb * 0.5
        high_hours = compressed_tb * 2.0
        return max(low_hours, 0.1), max(high_hours, 0.25)
    else:
        # Incremental — proportional to change size
        low_min = compressed_tb * 30    # ~30 min per TB of changes
        high_min = compressed_tb * 120  # ~120 min per TB of changes
        return max(low_min, 1.0), max(high_min, 2.0)


def calculate(inputs: CostInputs) -> CostEstimate:
    """Run the full cost estimate."""
    est = CostEstimate()
    t = inputs.table

    # Credit rate
    if inputs.credit_rate_override is not None:
        est.credit_rate_used = inputs.credit_rate_override
    else:
        est.credit_rate_used = CREDIT_RATES.get(
            inputs.provider_edition, CREDIT_RATES["business_critical"]
        )

    # Storage rate
    est.storage_rate_used = (
        STORAGE_RATE_CAPACITY_PER_TB_MONTH if inputs.capacity_pricing
        else STORAGE_RATE_PER_TB_MONTH
    )

    # Table sizing
    est.uncompressed_size_tb, est.compressed_size_tb = estimate_table_size(t)

    # Refreshes per day
    if inputs.refreshes_per_day is not None:
        est.refreshes_per_day = inputs.refreshes_per_day
    else:
        est.refreshes_per_day = max(1, 1440 // inputs.refresh_interval_minutes)

    # --- Initial replication (full table) ---
    init_compute, init_cloud = estimate_replication_credits(est.compressed_size_tb)
    est.initial_replication_credits = init_compute + init_cloud
    est.initial_replication_usd = est.initial_replication_credits * est.credit_rate_used
    est.initial_transfer_usd = estimate_transfer_cost(
        est.compressed_size_tb, inputs.same_region, inputs.same_cloud
    )
    est.initial_total_usd = est.initial_replication_usd + est.initial_transfer_usd

    # --- Ongoing daily replication (change volume only) ---
    change_fraction = t.daily_change_rate_pct / 100.0
    daily_change_tb = est.compressed_size_tb * change_fraction

    daily_compute, daily_cloud = estimate_replication_credits(daily_change_tb)
    # Multiply by refreshes — each refresh processes accumulated changes
    # but in practice Snowflake batches, so we use a sqrt scaling factor
    # for multiple refreshes (diminishing per-refresh volume)
    import math
    refresh_factor = math.sqrt(est.refreshes_per_day)  # sub-linear scaling
    est.daily_replication_credits = daily_compute * refresh_factor
    est.daily_cloud_svc_credits = daily_cloud * refresh_factor
    est.daily_replication_usd = est.daily_replication_credits * est.credit_rate_used
    est.daily_cloud_svc_usd = est.daily_cloud_svc_credits * est.credit_rate_used
    est.daily_transfer_usd = estimate_transfer_cost(
        daily_change_tb, inputs.same_region, inputs.same_cloud
    )
    est.daily_total_usd = (
        est.daily_replication_usd + est.daily_cloud_svc_usd + est.daily_transfer_usd
    )

    # --- Monthly ---
    est.monthly_replication_usd = (
        (est.daily_replication_usd + est.daily_cloud_svc_usd) * 30
    )
    est.monthly_storage_usd = est.compressed_size_tb * est.storage_rate_used
    est.monthly_transfer_usd = est.daily_transfer_usd * 30
    est.monthly_tss_kms_usd = 0.0
    if inputs.tss_enabled:
        est.monthly_tss_kms_usd = (
            (inputs.estimated_kms_calls_per_day / 10_000)
            * KMS_COST_PER_10K_REQUESTS * 30
        )
    est.monthly_total_usd = (
        est.monthly_replication_usd
        + est.monthly_storage_usd
        + est.monthly_transfer_usd
        + est.monthly_tss_kms_usd
    )

    # --- % of load/merge compute ---
    daily_repl_credits_total = est.daily_replication_credits + est.daily_cloud_svc_credits
    if inputs.load_merge_credits_per_day > 0:
        est.replication_pct_of_load = (
            daily_repl_credits_total / inputs.load_merge_credits_per_day * 100
        )
    else:
        est.replication_pct_of_load = 0.0

    # --- Latency ---
    est.initial_sync_hours_low, est.initial_sync_hours_high = estimate_latency(
        est.compressed_size_tb, is_initial=True
    )
    incremental_tb = daily_change_tb / max(est.refreshes_per_day, 1)
    est.incremental_sync_minutes_low, est.incremental_sync_minutes_high = estimate_latency(
        incremental_tb, is_initial=False
    )

    return est


def format_estimate(est: CostEstimate) -> str:
    """Pretty-print the cost estimate."""
    lines = [
        "=" * 65,
        " Snowflake Replication Cost Estimate: BC → VPS Private Sharing",
        "=" * 65,
        "",
        f"  Credit rate:          ${est.credit_rate_used:.2f}/credit",
        f"  Storage rate:         ${est.storage_rate_used:.2f}/TB/month",
        f"  Refreshes per day:    {est.refreshes_per_day}",
        "",
        "── Table Size ──────────────────────────────────────────────────",
        f"  Uncompressed:         {est.uncompressed_size_tb:.2f} TB",
        f"  Compressed (est):     {est.compressed_size_tb:.2f} TB",
        "",
        "── Initial Replication (one-time) ──────────────────────────────",
        f"  Compute credits:      {est.initial_replication_credits:,.1f}",
        f"  Compute cost:         ${est.initial_replication_usd:,.2f}",
        f"  Data transfer:        ${est.initial_transfer_usd:,.2f}",
        f"  Total initial:        ${est.initial_total_usd:,.2f}",
        "",
        "── Ongoing Daily ──────────────────────────────────────────────",
        f"  Replication credits:  {est.daily_replication_credits:,.1f}",
        f"  Replication cost:     ${est.daily_replication_usd:,.2f}",
        f"  Cloud services cost:  ${est.daily_cloud_svc_usd:,.2f}",
        f"  Data transfer:        ${est.daily_transfer_usd:,.2f}",
        f"  Total daily:          ${est.daily_total_usd:,.2f}",
        "",
        "── Monthly Summary ────────────────────────────────────────────",
        f"  Replication compute:  ${est.monthly_replication_usd:,.2f}",
        f"  SSA storage:          ${est.monthly_storage_usd:,.2f}",
        f"  Data transfer:        ${est.monthly_transfer_usd:,.2f}",
        f"  TSS/CMK (KMS calls):  ${est.monthly_tss_kms_usd:,.2f}",
        f"  TOTAL MONTHLY:        ${est.monthly_total_usd:,.2f}",
        "",
        "── As % of Load/Merge Compute ────────────────────────────────",
        f"  Replication credits as % of daily ETL:  {est.replication_pct_of_load:.1f}%",
        "",
        "── Latency Estimates ──────────────────────────────────────────",
        f"  Initial sync:         {est.initial_sync_hours_low:.1f} - {est.initial_sync_hours_high:.1f} hours",
        f"  Incremental refresh:  {est.incremental_sync_minutes_low:.0f} - {est.incremental_sync_minutes_high:.0f} minutes",
        "",
        "=" * 65,
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Snowflake BC→VPS Private Sharing Replication Cost Calculator"
    )
    parser.add_argument("--rows", type=int, default=80_000_000,
                        help="Number of rows (default: 80000000)")
    parser.add_argument("--columns", type=int, default=2_500,
                        help="Number of columns (default: 2500)")
    parser.add_argument("--avg-bytes", type=float, default=50.0,
                        help="Average bytes per cell uncompressed (default: 50)")
    parser.add_argument("--compression", type=float, default=4.0,
                        help="Compression ratio (default: 4.0)")
    parser.add_argument("--change-rate", type=float, default=5.0,
                        help="Daily change rate %% (default: 5.0)")
    parser.add_argument("--refresh-minutes", type=int, default=60,
                        help="Refresh interval in minutes (default: 60)")
    parser.add_argument("--credit-rate", type=float, default=None,
                        help="Override credit rate $/credit")
    parser.add_argument("--edition", default="business_critical",
                        choices=list(CREDIT_RATES.keys()),
                        help="Provider edition (default: business_critical)")
    parser.add_argument("--cross-region", action="store_true",
                        help="Cross-region transfer (default: same-region)")
    parser.add_argument("--cross-cloud", action="store_true",
                        help="Cross-cloud transfer")
    parser.add_argument("--no-tss", action="store_true",
                        help="Disable TSS/CMK cost estimate")
    parser.add_argument("--load-credits", type=float, default=100.0,
                        help="Daily ETL load/merge credits for comparison (default: 100)")
    parser.add_argument("--capacity-pricing", action="store_true",
                        help="Use capacity storage pricing ($23/TB vs $40/TB)")

    args = parser.parse_args()

    table = TableProfile(
        row_count=args.rows,
        column_count=args.columns,
        avg_bytes_per_column=args.avg_bytes,
        compression_ratio=args.compression,
        daily_change_rate_pct=args.change_rate,
    )
    inputs = CostInputs(
        table=table,
        provider_edition=args.edition,
        credit_rate_override=args.credit_rate,
        capacity_pricing=args.capacity_pricing,
        refresh_interval_minutes=args.refresh_minutes,
        same_region=not args.cross_region,
        same_cloud=not args.cross_cloud,
        tss_enabled=not args.no_tss,
        load_merge_credits_per_day=args.load_credits,
    )

    result = calculate(inputs)
    print(format_estimate(result))
