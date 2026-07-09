"""Tests for sim/units.py — unit standardization and IO conversion."""
import math

import pytest

from sim.units import (
    AIT_CL_MAX_RAW,
    AIT_PH_MAX_RAW,
    CL_MAX_MGL,
    CL_MIN_MGL,
    DEFAULT_KA_HOCL,
    EPS_H_MOLL,
    H_MAX_MOLL,
    M3H_TO_M3S,
    M3S_TO_M3H,
    MM_TO_M,
    M_TO_MM,
    PH_MAX,
    PH_MIN,
    SCALE_AIT_CL,
    SCALE_AIT_PH,
    SCALE_FIT,
    SCALE_LIT,
    UINT16_MAX,
    alpha_hocl,
    clamp_chlorine_mgL,
    clamp_h,
    clamp_ph,
    from_modbus_raw,
    h_to_ph,
    m3h_to_m3s,
    m3s_to_m3h,
    m_to_mm,
    mm_to_m,
    ph_to_h,
    to_modbus_raw,
)


# ---------------------------------------------------------------------------
# Length / volume / flow conversions
# ---------------------------------------------------------------------------

class TestLengthConversions:
    def test_m_to_mm_basic(self):
        assert m_to_mm(1.0) == 1000.0
        assert m_to_mm(0.5) == 500.0
        assert m_to_mm(0.0) == 0.0

    def test_mm_to_m_basic(self):
        assert mm_to_m(1000.0) == 1.0
        assert mm_to_m(500.0) == 0.5
        assert mm_to_m(0.0) == 0.0

    def test_roundtrip_m(self):
        for x in [0.0, 0.123, 1.0, 12.34, 1000.0]:
            assert mm_to_m(m_to_mm(x)) == pytest.approx(x, rel=1e-12)

    def test_roundtrip_mm(self):
        for x in [0.0, 1.0, 100.0, 12345.0]:
            assert m_to_mm(mm_to_m(x)) == pytest.approx(x, rel=1e-12)

    def test_negative_passes_through(self):
        # Negative lengths are unphysical but conversion math is still valid;
        # validation against unphysical values is the caller's responsibility.
        assert m_to_mm(-0.5) == -500.0

    def test_inf_rejected(self):
        with pytest.raises(ValueError):
            m_to_mm(math.inf)
        with pytest.raises(ValueError):
            mm_to_m(math.nan)


class TestFlowConversions:
    def test_m3s_to_m3h(self):
        assert m3s_to_m3h(1.0) == 3600.0
        # Plant nominal flow 8e-4 m³/s → 2.88 m³/h
        assert m3s_to_m3h(8.0e-4) == pytest.approx(2.88, rel=1e-12)

    def test_m3h_to_m3s(self):
        assert m3h_to_m3s(3600.0) == pytest.approx(1.0, rel=1e-12)
        assert m3h_to_m3s(2.88) == pytest.approx(8.0e-4, rel=1e-12)

    def test_roundtrip(self):
        for q in [0.0, 1e-5, 8e-4, 1.0, 12.5]:
            assert m3h_to_m3s(m3s_to_m3h(q)) == pytest.approx(q, rel=1e-12)

    def test_constants_consistent(self):
        assert M3S_TO_M3H == 3600.0
        assert M3H_TO_M3S == pytest.approx(1.0 / 3600.0, rel=1e-15)
        assert M_TO_MM == 1000.0
        assert MM_TO_M == 0.001


# ---------------------------------------------------------------------------
# pH ↔ [H⁺]
# ---------------------------------------------------------------------------

class TestPhConversions:
    def test_neutral_water(self):
        # pH 7.0 → [H⁺] = 1e-7
        h = ph_to_h(7.0)
        assert h == pytest.approx(1e-7, rel=1e-12)
        assert h_to_ph(h) == pytest.approx(7.0, rel=1e-12)

    def test_acid(self):
        # pH 2.0 → 1e-2
        assert ph_to_h(2.0) == pytest.approx(1e-2, rel=1e-12)

    def test_base(self):
        # pH 12.0 → 1e-12
        assert ph_to_h(12.0) == pytest.approx(1e-12, rel=1e-12)

    def test_roundtrip_full_range(self):
        for ph in [0.5, 1.0, 4.0, 7.0, 7.5, 10.0, 13.5]:
            assert h_to_ph(ph_to_h(ph)) == pytest.approx(ph, rel=1e-9)

    def test_h_to_ph_roundtrip(self):
        for h in [1e-13, 1e-10, 1e-7, 1e-4, 1e-1]:
            roundtrip = ph_to_h(h_to_ph(h))
            assert roundtrip == pytest.approx(h, rel=1e-9)

    def test_ph_out_of_range_rejected(self):
        with pytest.raises(ValueError):
            ph_to_h(-0.1)
        with pytest.raises(ValueError):
            ph_to_h(14.1)

    def test_ph_at_boundary_accepted(self):
        # exactly 0 and 14 should be valid (clamped to internal range)
        assert ph_to_h(PH_MIN) == pytest.approx(1.0, rel=1e-12)
        assert ph_to_h(PH_MAX) == EPS_H_MOLL  # clamped at H_MIN

    def test_h_to_ph_zero_rejected(self):
        with pytest.raises(ValueError):
            h_to_ph(0.0)
        with pytest.raises(ValueError):
            h_to_ph(-1e-7)

    def test_h_to_ph_clamp_below_eps(self):
        # input below EPS_H_MOLL should clamp to pH_max derivative,
        # which is -log10(EPS_H_MOLL) = 14
        assert h_to_ph(1e-30) == pytest.approx(14.0, rel=1e-12)


class TestClamps:
    def test_clamp_h_floor(self):
        assert clamp_h(1e-30) == EPS_H_MOLL

    def test_clamp_h_ceiling(self):
        assert clamp_h(2.0) == H_MAX_MOLL

    def test_clamp_h_inside_range_unchanged(self):
        assert clamp_h(1e-7) == pytest.approx(1e-7, rel=1e-15)

    def test_clamp_h_invalid(self):
        with pytest.raises(ValueError):
            clamp_h(math.nan)

    def test_clamp_ph(self):
        assert clamp_ph(-1.0) == 0.0
        assert clamp_ph(15.0) == 14.0
        assert clamp_ph(7.0) == 7.0

    def test_clamp_chlorine(self):
        assert clamp_chlorine_mgL(-1.0) == CL_MIN_MGL
        assert clamp_chlorine_mgL(99.0) == CL_MAX_MGL
        assert clamp_chlorine_mgL(0.5) == 0.5


# ---------------------------------------------------------------------------
# HOCl / OCl⁻ partition
# ---------------------------------------------------------------------------

class TestAlphaHocl:
    def test_low_ph_all_hocl(self):
        # at pH ≪ pKa (acidic), HOCl dominates → α ≈ 1
        h = ph_to_h(4.0)
        assert alpha_hocl(h) == pytest.approx(1.0, abs=1e-3)

    def test_high_ph_all_ocl(self):
        # at pH ≫ pKa (alkaline), OCl⁻ dominates → α ≈ 0
        h = ph_to_h(11.0)
        assert alpha_hocl(h) < 0.005

    def test_pka_crossover(self):
        # at pH = pKa, α = 0.5
        # pKa for HOCl = -log10(2.9e-8) ≈ 7.538
        pka = -math.log10(DEFAULT_KA_HOCL)
        h = ph_to_h(pka)
        assert alpha_hocl(h) == pytest.approx(0.5, abs=1e-6)

    def test_returns_in_unit_interval(self):
        for ph in [0.1, 2.5, 5.0, 7.0, 7.5, 9.0, 13.5]:
            h = ph_to_h(ph)
            a = alpha_hocl(h)
            assert 0.0 <= a <= 1.0

    def test_invalid_inputs_rejected(self):
        with pytest.raises(ValueError):
            alpha_hocl(-1e-7)
        with pytest.raises(ValueError):
            alpha_hocl(0.0)
        with pytest.raises(ValueError):
            alpha_hocl(1e-7, Ka=0)
        with pytest.raises(ValueError):
            alpha_hocl(1e-7, Ka=-1)


# ---------------------------------------------------------------------------
# Modbus raw integer scaling
# ---------------------------------------------------------------------------

class TestModbusScaling:
    def test_lit_to_raw(self):
        # 500.0 mm × 10 = 5000 raw
        assert to_modbus_raw(500.0, SCALE_LIT) == 5000
        # 1234.5 mm × 10 = 12345
        assert to_modbus_raw(1234.5, SCALE_LIT) == 12345

    def test_lit_from_raw(self):
        assert from_modbus_raw(5000, SCALE_LIT) == 500.0

    def test_lit_roundtrip(self):
        for mm in [0.0, 1.5, 500.0, 999.9, 6000.0]:
            raw = to_modbus_raw(mm, SCALE_LIT)
            recovered = from_modbus_raw(raw, SCALE_LIT)
            # discretization step is 0.1 mm
            assert recovered == pytest.approx(mm, abs=0.05)

    def test_fit_to_raw(self):
        # 2.88 m³/h × 100 = 288 raw
        assert to_modbus_raw(2.88, SCALE_FIT) == 288

    def test_pH_to_raw(self):
        # 7.04 pH × 100 = 704 raw
        assert to_modbus_raw(7.04, SCALE_AIT_PH) == 704
        # max pH 14.0 → 1400, capped at AIT_PH_MAX_RAW
        assert to_modbus_raw(14.0, SCALE_AIT_PH, max_raw=AIT_PH_MAX_RAW) == 1400
        # over-range clamps to max_raw
        assert to_modbus_raw(20.0, SCALE_AIT_PH, max_raw=AIT_PH_MAX_RAW) == 1400

    def test_chlorine_to_raw(self):
        # 0.5 mg/L × 100 = 50 raw
        assert to_modbus_raw(0.5, SCALE_AIT_CL) == 50
        # 10 mg/L → 1000 (max)
        assert to_modbus_raw(10.0, SCALE_AIT_CL, max_raw=AIT_CL_MAX_RAW) == 1000

    def test_negative_clamps_to_zero(self):
        assert to_modbus_raw(-1.0, SCALE_LIT) == 0
        assert to_modbus_raw(-0.001, SCALE_FIT) == 0

    def test_overflow_clamps_to_max(self):
        assert to_modbus_raw(1e9, SCALE_LIT) == UINT16_MAX

    def test_to_modbus_raw_invalid_scale(self):
        with pytest.raises(ValueError):
            to_modbus_raw(1.0, 0)
        with pytest.raises(ValueError):
            to_modbus_raw(1.0, -1.0)

    def test_to_modbus_raw_invalid_max(self):
        with pytest.raises(ValueError):
            to_modbus_raw(1.0, SCALE_LIT, max_raw=-1)
        with pytest.raises(ValueError):
            to_modbus_raw(1.0, SCALE_LIT, max_raw=UINT16_MAX + 1)

    def test_from_modbus_raw_invalid_raw(self):
        with pytest.raises(ValueError):
            from_modbus_raw(-1, SCALE_LIT)
        with pytest.raises(ValueError):
            from_modbus_raw(UINT16_MAX + 1, SCALE_LIT)

    def test_from_modbus_raw_non_int(self):
        with pytest.raises(TypeError):
            from_modbus_raw(5000.5, SCALE_LIT)  # type: ignore[arg-type]

    def test_constants_consistent_with_original_sim(self):
        # These must match the existing wt-nids-simulator's plant_config.SCALE
        assert SCALE_LIT == 10.0
        assert SCALE_FIT == 100.0
        assert SCALE_AIT_PH == 100.0
        assert SCALE_AIT_CL == 100.0
        assert AIT_PH_MAX_RAW == 1400
        assert AIT_CL_MAX_RAW == 1000


# ---------------------------------------------------------------------------
# Generic finite-input validation
# ---------------------------------------------------------------------------

class TestFiniteValidation:
    @pytest.mark.parametrize("fn,arg", [
        (m_to_mm, math.inf),
        (m_to_mm, math.nan),
        (mm_to_m, -math.inf),
        (m3s_to_m3h, math.nan),
        (m3h_to_m3s, math.inf),
        (clamp_h, math.nan),
        (clamp_ph, math.inf),
        (clamp_chlorine_mgL, math.nan),
    ])
    def test_finite_required(self, fn, arg):
        with pytest.raises(ValueError):
            fn(arg)
