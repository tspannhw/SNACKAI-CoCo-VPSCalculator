"""
Unit tests for cost_calculator.py
"""

import math
import pytest

from cost_calculator import (
    TableProfile,
    CostInputs,
    CostEstimate,
    calculate,
    estimate_table_size,
    estimate_replication_credits,
    estimate_transfer_cost,
    estimate_latency,
    format_estimate,
    CREDIT_RATES,
    STORAGE_RATE_PER_TB_MONTH,
    STORAGE_RATE_CAPACITY_PER_TB_MONTH,
    DATA_TRANSFER_SAME_REGION,
    DATA_TRANSFER_CROSS_REGION_SAME_CLOUD,
    DATA_TRANSFER_CROSS_CLOUD,
)


# ---------------------------------------------------------------------------
# Table sizing tests
# ---------------------------------------------------------------------------
class TestTableSizing:
    def test_default_table(self):
        t = TableProfile()  # 80M x 2500 x 50 bytes
        uncomp, comp = estimate_table_size(t)
        # 80M * 2500 * 50 = 10^13 bytes = ~9.09 TB uncompressed
        assert 9.0 < uncomp < 9.5
        # At 4x compression -> ~2.27 TB
        assert 2.0 < comp < 2.5

    def test_small_table(self):
        t = TableProfile(row_count=1000, column_count=10, avg_bytes_per_column=8)
        uncomp, comp = estimate_table_size(t)
        # 1000 * 10 * 8 = 80,000 bytes -> tiny
        assert uncomp < 0.001
        assert comp < 0.001

    def test_zero_compression_raises_no_error(self):
        # compression_ratio=1 means no compression
        t = TableProfile(compression_ratio=1.0)
        uncomp, comp = estimate_table_size(t)
        assert uncomp == pytest.approx(comp, rel=0.01)

    def test_single_column(self):
        t = TableProfile(row_count=1_000_000, column_count=1, avg_bytes_per_column=100)
        uncomp, comp = estimate_table_size(t)
        # 1M * 1 * 100 = 100MB = ~0.0001 TB
        assert uncomp < 0.001

    def test_max_width(self):
        t = TableProfile(row_count=1_000_000, column_count=10_000, avg_bytes_per_column=50)
        uncomp, _ = estimate_table_size(t)
        # 1M * 10000 * 50 = 5*10^11 = ~0.45 TB
        assert 0.4 < uncomp < 0.5


# ---------------------------------------------------------------------------
# Replication credit tests
# ---------------------------------------------------------------------------
class TestReplicationCredits:
    def test_positive_credits(self):
        compute, cloud = estimate_replication_credits(1.0)
        assert compute > 0
        assert cloud > 0

    def test_zero_data(self):
        compute, cloud = estimate_replication_credits(0.0)
        assert compute == 0.0
        assert cloud == 0.0

    def test_compute_multiplier(self):
        compute, cloud = estimate_replication_credits(1.0)
        # compute uses 2x multiplier, cloud uses 0.35x
        # ratio should be 2.0 / 0.35 ≈ 5.71
        ratio = compute / cloud
        assert 5.5 < ratio < 5.9

    def test_linear_scaling(self):
        c1, _ = estimate_replication_credits(1.0)
        c2, _ = estimate_replication_credits(2.0)
        assert c2 == pytest.approx(c1 * 2, rel=0.01)


# ---------------------------------------------------------------------------
# Transfer cost tests
# ---------------------------------------------------------------------------
class TestTransferCost:
    def test_same_region_free(self):
        cost = estimate_transfer_cost(10.0, same_region=True, same_cloud=True)
        assert cost == 0.0

    def test_cross_region_same_cloud(self):
        cost = estimate_transfer_cost(1.0, same_region=False, same_cloud=True)
        assert cost == DATA_TRANSFER_CROSS_REGION_SAME_CLOUD

    def test_cross_cloud(self):
        cost = estimate_transfer_cost(1.0, same_region=False, same_cloud=False)
        assert cost == DATA_TRANSFER_CROSS_CLOUD

    def test_cross_cloud_same_region_false(self):
        # If cross-cloud, same_region is irrelevant (different clouds)
        cost = estimate_transfer_cost(1.0, same_region=True, same_cloud=False)
        # same_region=True but same_cloud=False -> should still be zero
        # because same_region AND same_cloud must be True for free
        assert cost == DATA_TRANSFER_CROSS_CLOUD


# ---------------------------------------------------------------------------
# Latency tests
# ---------------------------------------------------------------------------
class TestLatency:
    def test_initial_sync_range(self):
        low, high = estimate_latency(2.3, is_initial=True)
        assert low > 0
        assert high > low

    def test_incremental_range(self):
        low, high = estimate_latency(0.1, is_initial=False)
        assert low >= 1.0  # minimum 1 minute
        assert high >= 2.0

    def test_zero_data_minimum(self):
        low, high = estimate_latency(0.0, is_initial=True)
        assert low >= 0.1  # enforced minimum
        assert high >= 0.25


# ---------------------------------------------------------------------------
# Full calculation tests
# ---------------------------------------------------------------------------
class TestCalculate:
    def test_default_inputs(self):
        inputs = CostInputs()
        est = calculate(inputs)
        assert est.compressed_size_tb > 0
        assert est.monthly_total_usd > 0
        assert est.initial_total_usd > 0

    def test_credit_rate_override(self):
        inputs = CostInputs(credit_rate_override=5.0)
        est = calculate(inputs)
        assert est.credit_rate_used == 5.0

    def test_credit_rate_from_edition(self):
        for edition, expected_rate in CREDIT_RATES.items():
            inputs = CostInputs(provider_edition=edition)
            est = calculate(inputs)
            assert est.credit_rate_used == expected_rate

    def test_same_region_no_transfer(self):
        inputs = CostInputs(same_region=True, same_cloud=True)
        est = calculate(inputs)
        assert est.initial_transfer_usd == 0.0
        assert est.daily_transfer_usd == 0.0
        assert est.monthly_transfer_usd == 0.0

    def test_cross_region_has_transfer(self):
        inputs = CostInputs(same_region=False, same_cloud=True)
        est = calculate(inputs)
        assert est.initial_transfer_usd > 0
        assert est.monthly_transfer_usd > 0

    def test_tss_cost_when_enabled(self):
        inputs = CostInputs(tss_enabled=True, estimated_kms_calls_per_day=10_000)
        est = calculate(inputs)
        assert est.monthly_tss_kms_usd > 0

    def test_tss_cost_when_disabled(self):
        inputs = CostInputs(tss_enabled=False)
        est = calculate(inputs)
        assert est.monthly_tss_kms_usd == 0.0

    def test_capacity_pricing(self):
        inputs_ondemand = CostInputs(capacity_pricing=False)
        inputs_capacity = CostInputs(capacity_pricing=True)
        est_od = calculate(inputs_ondemand)
        est_cap = calculate(inputs_capacity)
        assert est_od.storage_rate_used == STORAGE_RATE_PER_TB_MONTH
        assert est_cap.storage_rate_used == STORAGE_RATE_CAPACITY_PER_TB_MONTH
        assert est_od.monthly_storage_usd > est_cap.monthly_storage_usd

    def test_refreshes_per_day(self):
        inputs = CostInputs(refresh_interval_minutes=60)
        est = calculate(inputs)
        assert est.refreshes_per_day == 24

        inputs = CostInputs(refresh_interval_minutes=1440)
        est = calculate(inputs)
        assert est.refreshes_per_day == 1

    def test_refreshes_override(self):
        inputs = CostInputs(refreshes_per_day=48)
        est = calculate(inputs)
        assert est.refreshes_per_day == 48

    def test_pct_of_load(self):
        inputs = CostInputs(load_merge_credits_per_day=100.0)
        est = calculate(inputs)
        assert est.replication_pct_of_load > 0

    def test_zero_load_credits(self):
        inputs = CostInputs(load_merge_credits_per_day=0.0)
        est = calculate(inputs)
        assert est.replication_pct_of_load == 0.0

    def test_high_change_rate(self):
        table = TableProfile(daily_change_rate_pct=100.0)
        inputs = CostInputs(table=table)
        est = calculate(inputs)
        assert est.daily_total_usd > 0

    def test_low_change_rate(self):
        table = TableProfile(daily_change_rate_pct=0.1)
        inputs = CostInputs(table=table)
        est = calculate(inputs)
        assert est.daily_total_usd >= 0


# ---------------------------------------------------------------------------
# Format tests
# ---------------------------------------------------------------------------
class TestFormat:
    def test_format_output(self):
        est = calculate(CostInputs())
        output = format_estimate(est)
        assert "BC → VPS" in output
        assert "Monthly" in output.upper() or "MONTHLY" in output
        assert "$" in output

    def test_format_contains_all_sections(self):
        est = calculate(CostInputs())
        output = format_estimate(est)
        assert "Table Size" in output
        assert "Initial Replication" in output
        assert "Ongoing Daily" in output
        assert "Monthly Summary" in output
        assert "Latency" in output


# ---------------------------------------------------------------------------
# Edge case tests
# ---------------------------------------------------------------------------
class TestEdgeCases:
    def test_minimum_table(self):
        table = TableProfile(row_count=1, column_count=1, avg_bytes_per_column=1)
        inputs = CostInputs(table=table)
        est = calculate(inputs)
        assert est.compressed_size_tb >= 0
        assert est.monthly_total_usd >= 0

    def test_very_wide_table(self):
        table = TableProfile(row_count=1_000_000, column_count=10_000)
        inputs = CostInputs(table=table)
        est = calculate(inputs)
        assert est.compressed_size_tb > 0

    def test_very_tall_table(self):
        table = TableProfile(row_count=10_000_000_000, column_count=10)
        inputs = CostInputs(table=table)
        est = calculate(inputs)
        assert est.compressed_size_tb > 0

    def test_high_compression(self):
        table = TableProfile(compression_ratio=10.0)
        inputs = CostInputs(table=table)
        est = calculate(inputs)
        assert est.compressed_size_tb < est.uncompressed_size_tb / 9


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
