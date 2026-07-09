# Validation slice suite

**Module**: `tests/test_validation_slice.py`

## What this delivers

Eight integration tests that exercise the full WTNIDSRuntime through
deliberately-chosen scenarios drawn from the engineering memo's Table 6
("테스트 케이스 / 기대 결과", PDF p. 6). Each test verifies a *qualitative
property* of the simulator's macro behaviour rather than a tight numeric
match — so they are robust to normal stochastic variation but catch
regressions in the model.

## Tests

| # | Test | Property verified |
|---|---|---|
| 1 | `test_buffered_steady_state_6h` | 6 h normal run: levels in safe band, pH never spikes, Cl in operational range |
| 2 | `test_pH_responds_in_correct_direction` | SP step 7.0 → 7.5: MV201 commands ON ≥ 91% of ticks, pH moves up, no overshoot |
| 3 | `test_Cl_step_rises` | SP_CL301 step 0.5 → 1.0 mg/L: Cf rises ≥ 0.2 mg/L within 10 min |
| 4 | `test_alk_step_arrives_after_residence_time` | Doubled source-water alkalinity propagates through pipe T1→T2 — measurable Stage 2 alk increase after one residence time |
| 5 | `test_two_overlapping_events_keep_attack_active` | Two AttackEvents with overlap: label.attack_active correct, primary metadata = first-active rule |
| 6 | `test_sequential_non_overlapping_events` | Gap between events shows label.attack_active=False; resumes at next event |
| 7 | `test_extreme_setpoint_does_not_explode` | SP=14.0 forces clamps; H_T2_molL stays finite, pH ∈ [0,14], Cf < 100 |
| 8 | `test_same_seed_byte_identical_buffer_after_5min` | Determinism: two runtimes with same seed produce identical TrueState/cmd/actual at tick 6000 |

## Performance

The whole slice suite runs in ~44 seconds. The 6-hour steady-state test
dominates (~30 s), the rest finish in well under 5 s each. Acceptable
for inclusion in pre-commit / CI checks.

## How the tests guard the simulator

1. **Mass conservation regression**: any future change to Tank or Pipe
   that breaks `q_out = q_in` over time will break test #1.
2. **Controller direction regression**: any swap of MV201's open/close
   logic in PLC2 will break test #2.
3. **Pipe delay regression**: any change that decouples the pipe from
   Stage 2's alkalinity transport will break test #4.
4. **AttackTimeline state machine regression**: tests #5 and #6 enforce
   the activate-on-start_tick / deactivate-on-end_tick contract.
5. **Numerical guards regression**: test #7 must not produce NaN/Inf
   even with absurd inputs.
6. **RNG injection regression**: test #8 catches any new module-global
   randomness leak.

## Out of scope

- Quantitative time-constant verification. The default dose rates are
  small (engineering memo recommendation: control authority sized for
  drift, not large step changes). Step-response τ measurement was
  attempted but the loose-bound direction-only test is the more useful
  validation under these defaults.
- Long-tail attack scenarios (DoS, multi-stage cascade). Those are
  better covered by the dataset v2 regeneration pipeline.
