# On-ramp merging with a HOCBF-CLF-QP safety filter

Companion code to Sect. 7.4 ("Merging as a HOCBF-CLF-QP") and the merging figure of the review *Safe Reinforcement Learning for
Autonomous Vehicles: A Systematic Review of Methods, Safety Assurance, Applications, and Future Directions*.
It implements Eqs. (69)–(71) of the review in about 250 lines of Python, using only `numpy`.

```bash
python merging_qp.py                                 # untrained, deliberately aggressive policy, 200 episodes
python merging_qp.py --train                         # tune the policy by the cross-entropy method behind the filter
python merging_qp.py --train --trace trace.csv       # also write one episode's trajectory (panel b of the merging figure)
```

## What it shows

* **Setting.** The ego drives on an on-ramp toward the merge point `z = L`; mainline vehicles drive at a common constant
  speed and never yield (a worst case for the ego). Positions are measured along each path, so the ramp and the main lane
  share the coordinate `z` (Eq. 69).
* **Learning part.** A small parametric policy stands in for an RL agent. Upstream of the control zone it chooses a
  target gap (the merge order) and steers toward it; inside the zone it proposes an acceleration `u_RL`. With `--train`,
  its four parameters are tuned by the cross-entropy method, a black-box policy-search RL method, with the filter in
  the loop.
* **Safety part.** Inside the zone, the filter solves the scalar HOCBF-CLF-QP of Eq. (71) in closed form: HOCBF rows for
  the vehicle ahead (`h_m`, Eq. 70) and the vehicle behind (`h'_m`), speed-limit CBFs, a CLF row with slack for the
  reference speed, and input bounds.
* **Admissibility.** The HOCBF guarantee (Proposition 5) holds only if the ego enters the zone inside the HOCBF safe
  sets (`h >= 0` and `psi_1 >= 0` for both barriers). Episodes that do not are counted as `inadmissible_entries`, and
  the training return penalizes them, which is how the policy learns merge orders that the filter can hold.

## Results with the default seeds (`results_trained.json`, `results_untrained.json`)

| Policy | Filter | Collision rate | Inadmissible zone entries (of 200) | Min. barrier, admissible entries |
|---|---|---|---|---|
| untrained | yes | 0.00 | 73 | 0.076 |
| untrained | no  | 0.75 | 73 | −100.2 |
| trained (CEM) | yes | 0.00 | 21 | 0.007 |
| trained (CEM) | no  | 0.72 | 21 | −98.5 |

Read the files for intervention rates, speeds and infeasible steps. In a few admissible episodes the QP still became
infeasible for some steps: the follower closed in faster than the ego could accelerate within `u_max`, the feasibility
problem discussed in Sect. 2.7 of the review. The fallback then brakes within the front bound, and the barrier stayed
non-negative in these runs, but the guarantee does not cover these steps.

## Limits

This is a teaching example, not a benchmark: a one-dimensional model with exact double-integrator dynamics, known
constant mainline speeds (`a_j = 0`), no perception error and no lateral motion. Each of these is an assumption that the
review identifies as a condition of real guarantees (Sects. 2.9 and 12).

License: MIT (see the repository root).
