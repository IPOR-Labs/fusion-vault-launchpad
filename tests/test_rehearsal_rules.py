"""deploy.rehearsal_rules — the pure half of the fork rehearsal (SDK-free)."""
import pytest

from deploy.rehearsal_rules import (
    DEFAULT_MAX_NAV_DRIFT_BPS,
    RehearsalBatch,
    bps_of,
    coverage_problems,
    deposit_problems,
    execute_problems,
    functional_fuses,
    max_drift_bps,
    resolve_deposit_amount,
    allowed_gap_bps,
    gap_fits,
    largest_safe_amount,
    swap_cost_problems,
    swap_gap_bps,
    to_wad,
    withdrawal_mode,
    withdrawal_problems,
)

USDC = 10**6


def _cfg(fuses=("AaveV3SupplyFuse",), window=0, rehearsal=None):
    raw = {"fuses": [{"name": f} for f in fuses], "withdraw_manager": {"window_seconds": window}}
    if rehearsal is not None:
        raw["rehearsal"] = rehearsal
    return raw


def test_bps_of():
    assert bps_of(0, 0) == 0.0
    assert bps_of(5, 0) == float("inf")
    assert bps_of(-100, 10_000) == 100.0


def test_withdrawal_mode_follows_the_window():
    assert withdrawal_mode(_cfg(window=0)) == "instant"
    assert withdrawal_mode(_cfg(window=604800)) == "scheduled"
    assert withdrawal_mode({}) == "instant"


def test_deposit_amount_and_drift_defaults():
    assert resolve_deposit_amount(_cfg(), 6) == 1_000 * USDC
    assert resolve_deposit_amount(_cfg(rehearsal={"deposit_underlying": "10000"}), 6) == 10_000 * USDC
    assert resolve_deposit_amount(_cfg(rehearsal={"deposit_underlying": "0.5"}), 18) == 5 * 10**17
    assert max_drift_bps(_cfg()) == DEFAULT_MAX_NAV_DRIFT_BPS
    assert max_drift_bps(_cfg(rehearsal={"max_nav_drift_bps": 25})) == 25


# --- coverage ---

def test_every_declared_fuse_must_be_exercised():
    cfg = _cfg(fuses=("MorphoFlashLoanFuse", "MorphoBorrowFuse"))
    batches = [RehearsalBatch("open", [], ["MorphoFlashLoanFuse"])]
    p = coverage_problems(cfg, batches)
    assert len(p) == 1 and "MorphoBorrowFuse declared but never executed" in p[0]
    assert coverage_problems(cfg, [RehearsalBatch("open", [], ["MorphoFlashLoanFuse", "MorphoBorrowFuse"])]) == []


def test_allow_unexercised_opt_out_and_undeclared_exercise():
    cfg = _cfg(fuses=("AaveV3SupplyFuse", "MerklClaimFuse"), rehearsal={"allow_unexercised": ["MerklClaimFuse"]})
    assert coverage_problems(cfg, [RehearsalBatch("s", [], ["AaveV3SupplyFuse"])]) == []
    p = coverage_problems(cfg, [RehearsalBatch("s", [], ["AaveV3SupplyFuse", "GhostFuse"])])
    assert any("does not declare" in x for x in p)


def test_functional_fuses_lists_declared_names():
    assert functional_fuses(_cfg(fuses=("A", "B"))) == ["A", "B"]


# --- deposit ---

def test_deposit_credited_exactly_passes_and_double_count_fails():
    assert deposit_problems(1_000 * USDC, 0, 1_000 * USDC, 10**8) == []
    assert deposit_problems(1_000 * USDC, 0, 1_000 * USDC - 1, 10**8) == []          # share rounding
    p = deposit_problems(1_000 * USDC, 0, 2_000 * USDC, 10**8)
    assert p and "counted twice" in p[0]
    assert any("no shares" in x for x in deposit_problems(1_000 * USDC, 0, 1_000 * USDC, 0))


# --- execute ---

def test_execute_within_drift_and_consistent_cache_passes():
    nav = 10_000 * USDC
    after = nav - 30 * USDC   # 30 bps swap cost
    assert execute_problems("loop", nav, after, after, {"MORPHO": after, "ERC20": 0}, 100) == []


def test_execute_nav_jump_up_is_double_counting():
    nav = 10_000 * USDC
    p = execute_problems("loop", nav, nav * 2, nav * 2, {}, 100)
    assert p and "counted twice" in p[0] and "up" in p[0]


def test_execute_nav_drop_beyond_limit_is_value_loss():
    nav = 10_000 * USDC
    p = execute_problems("loop", nav, nav // 2, nav // 2, {}, 100)
    assert p and "vanished" in p[0]


def test_execute_cached_vs_refreshed_mismatch_is_a_graph_problem():
    nav = 10_000 * USDC
    p = execute_problems("loop", nav, nav, nav - 500 * USDC, {}, 100)
    assert p and "dependency graph" in p[0]


def test_execute_market_worth_more_than_the_vault_is_flagged():
    nav = 10_000 * USDC
    p = execute_problems("loop", nav, nav, nav, {"MORPHO": nav + 10 * USDC}, 100)
    assert p and "MORPHO" in p[0] and "counted twice" in p[0]


# --- withdrawal ---

def test_withdrawal_paid_in_full_passes():
    assert withdrawal_problems(500 * USDC, 500 * USDC, 10_000 * USDC, 9_500 * USDC) == []
    # share rounding on redeemFromRequest: 5,215 raw short on 14,970 USDC (0.003 bps) is not a shortfall
    assert withdrawal_problems(14_970_020_373, 14_970_015_158, 29_940_040_996, 29_940_040_996 - 14_970_015_158) == []


def test_withdrawal_short_or_nav_mismatch_fails():
    assert any("paid" in x for x in withdrawal_problems(500 * USDC, 400 * USDC, 10_000 * USDC, 9_600 * USDC))
    assert any("moved totalAssets" in x for x in withdrawal_problems(500 * USDC, 500 * USDC, 10_000 * USDC, 9_000 * USDC))


# --- swap sizing: a quoted swap is judged before it is sent --------------------------------

WAD = 10**18


def test_to_wad_scales_token_and_price_decimals():
    assert to_wad(25_000 * USDC, 99_989_397, 6 + 8) == 24_997_349_250_000_000_000_000   # USDC at 0.99989397
    assert to_wad(10**18, 1_592 * 10**8, 18 + 8) == 1_592 * WAD                          # wstETH at 1592
    assert to_wad(5, 2, 20) == 0                                                         # rounds down, as the fuse does


def test_swap_gap_is_signed():
    assert swap_gap_bps(10_000 * WAD, 9_970 * WAD) == pytest.approx(30.0)    # pays 30 bps less than the oracle
    assert swap_gap_bps(10_000 * WAD, 10_020 * WAD) == pytest.approx(-20.0)  # pays more
    with pytest.raises(ValueError):
        swap_gap_bps(0, 1)


def test_small_clip_inside_both_limits_passes():
    # 1,000 swapped on 400 of equity (2.5x), 27 bps below the oracle = 67.5 bps of totalAssets
    assert swap_cost_problems("open", 1_000 * WAD, 997_300 * WAD // 1_000, 400 * WAD, 200, fuse_cap_bps=200) == []


def test_leverage_turns_a_small_gap_into_a_drift_failure():
    # 25,000 swapped on 10,000 of equity, 157.6 bps below the oracle: inside the 2% cap, 394 bps of totalAssets
    probs = swap_cost_problems("open", 25_000 * WAD, 24_606 * WAD, 10_000 * WAD, 100, fuse_cap_bps=200)
    assert len(probs) == 1
    assert "route too thin" in probs[0] and "394.0 bps of totalAssets (limit 100)" in probs[0]
    assert "157.6 bps below" in probs[0]


def test_quote_beyond_the_fuse_cap_is_reported_as_a_revert():
    probs = swap_cost_problems("open", 25_000 * WAD, 16_500 * WAD, 10_000 * WAD, 100_000, fuse_cap_bps=200)
    assert len(probs) == 1 and "UniversalTokenSwapperFuseSlippageFail" in probs[0] and "200 bps cap" in probs[0]


def test_unknown_fuse_cap_still_applies_the_drift_limit():
    assert swap_cost_problems("open", 1_000 * WAD, 999 * WAD, 400 * WAD, 200, fuse_cap_bps=None) == []
    assert swap_cost_problems("open", 1_000 * WAD, 900 * WAD, 400 * WAD, 200, fuse_cap_bps=None)


def test_a_quote_far_above_the_oracle_also_trips_the_drift_limit():
    # the unwind into a pool the open has just pushed: NAV would jump up, which the engine reads as double counting
    probs = swap_cost_problems("unwind", 1_000 * WAD, 1_100 * WAD, 400 * WAD, 200, fuse_cap_bps=200)
    assert len(probs) == 1 and "above the vault oracle" in probs[0]


# --- size ladder: several quotes in one pass, the largest single swap that fits ---------------

def test_allowed_gap_is_the_tighter_of_drift_over_leverage_and_the_fuse_cap():
    assert allowed_gap_bps(2.5, 200, fuse_cap_bps=200) == pytest.approx(80.0)   # drift limit binds
    assert allowed_gap_bps(0.5, 200, fuse_cap_bps=200) == pytest.approx(200.0)  # fuse cap binds
    assert allowed_gap_bps(2.5, 200) == pytest.approx(80.0)
    with pytest.raises(ValueError):
        allowed_gap_bps(0, 200)


def test_gap_fits_treats_a_missing_quote_as_a_miss_and_a_quote_above_the_oracle_as_drift():
    assert gap_fits(26.7, 2.5, 200, 200)
    assert not gap_fits(None, 2.5, 200, 200)
    assert not gap_fits(157.6, 2.5, 200, 200)     # inside the 2% cap, 394 bps of totalAssets
    assert not gap_fits(-90.0, 2.5, 200, 200)     # pays more than the oracle: totalAssets would jump


def test_largest_safe_amount_stops_at_the_first_size_that_does_not_fit():
    ladder = [(100, 24.8), (1_000, 26.7), (5_000, 32.3), (10_000, 79.0), (25_000, 3390.7), (50_000, None)]
    assert largest_safe_amount(ladder, 2.5, 200, 200) == 10_000
    assert largest_safe_amount(list(reversed(ladder)), 2.5, 200, 200) == 10_000   # order of quoting does not matter
    assert largest_safe_amount(ladder, 2.5, 60, 200) is None                      # even the smallest costs 62 bps


def test_a_size_that_fits_above_one_that_does_not_is_not_trusted():
    assert largest_safe_amount([(100, 20.0), (1_000, 500.0), (5_000, 20.0)], 2.5, 200, 200) == 100
