#!/usr/bin/env python3
"""On-ramp merging with a HOCBF-CLF-QP safety filter (companion code to Sect. 7.4 of the review).

The ego vehicle drives on an on-ramp toward the merge point z = L and must enter a stream of mainline vehicles.
Positions are measured along each path from the start of the control zone (Eq. 69 of the review), so the ramp and the
main lane share the coordinate z. A learning policy chooses (i) the gap to merge into (which mainline vehicle j will be
ahead and which vehicle k will be behind) and (ii) an acceleration u_RL. The safety filter executes

    u* = argmin_{u, eps} (u - u_RL)^2 + p eps^2
         s.t. HOCBF rows for h_m (behind j) and h'_m (ahead of k), speed-limit CBFs, CLF row with slack eps,
              u_min <= u <= u_max                                                    (Eqs. 69-71 of the review)

with h_m = z_j - z_e - Phi(z_e), h'_m = z_e - z_k - Phi(z_k), Phi(z) = d_m * min(z/L, 1) (the merging gap grows to its
full value at the merge point), linear class-K functions alpha_i(r) = p_i r, and the CLF V = (v_e - v_ref)^2.
Because u is a scalar, the QP has a closed-form solution (see `filter_qp`).

Mainline vehicles drive at constant, randomly drawn speeds and do not yield (a worst case for the ego). With exact
double-integrator dynamics, the HOCBF conditions keep h_m and h'_m non-negative as long as the QP is feasible and the
initial state lies in the HOCBF safe sets (Proposition 5 of the review); infeasible steps are counted and reported.

The "policy" is a small parametric controller standing in for an RL agent. `--train` tunes its parameters by the
cross-entropy method (a black-box policy-search RL method) with the filter in the loop, to show RL under a safety
filter; without it, a deliberately aggressive untrained policy is used. This is a teaching example, not a benchmark.

    python merging_qp.py                      # 200 episodes, aggressive policy, with and without the filter
    python merging_qp.py --train              # tune the policy with CEM behind the filter, then evaluate
    python merging_qp.py --trace trace.csv    # also write one episode's trajectory (used for the merging figure, panel b)

Requires only numpy (Python >= 3.9).
"""
from __future__ import annotations

import argparse
import csv
import json
from dataclasses import dataclass, field

import numpy as np


@dataclass
class Params:
    L: float = 200.0          # distance from the start of the control zone to the merge point (m)
    L_end: float = 320.0      # end of the episode (m)
    d_m: float = 12.0         # full merging gap at the merge point (m), includes the vehicle length
    veh_len: float = 4.5      # vehicle length (m); a gap below this after the merge point is a collision
    p1: float = 0.6           # HOCBF class-K gains alpha_i(r) = p_i r (1/s)
    p2: float = 0.6
    gamma_v: float = 1.0      # speed-limit CBF gain (1/s)
    v_min: float = 0.0
    v_max: float = 30.0
    u_min: float = -6.0       # braking limit (m/s^2)
    u_max: float = 3.0
    c3: float = 0.5           # CLF decay rate (1/s)
    p_slack: float = 10.0     # CLF slack weight
    dt: float = 0.05          # step (s)
    T_max: float = 40.0       # episode time limit (s)
    v_ref: float = 25.0       # CLF reference speed (m/s)


@dataclass
class Policy:
    """Parametric stand-in for an RL policy, theta = (v_target, gain, gap_bias, k_track).
    Upstream of the control zone it picks a target gap (arrival-time matching, shifted by gap_bias seconds) and steers
    toward the gap's midpoint; inside the zone it tracks v_target. The safety filter acts only inside the zone."""
    theta: np.ndarray = field(default_factory=lambda: np.array([30.0, 1.5, 0.0, 0.3]))

    def choose_gap(self, t_e, gap_times):
        return int(np.argmin([abs(t - (t_e + self.theta[2])) for t in gap_times]))

    def accel(self, z_e, v_e, target_mid=None, v_main=None):
        v_target, gain, _, k_track = self.theta
        if target_mid is not None:                     # upstream: align with the chosen gap
            return k_track * (target_mid - z_e) + gain * (v_main - v_e)
        return gain * (v_target - v_e)


def phi(z, P):
    return P.d_m * min(max(z, 0.0) / P.L, 1.0)


def dphi(z, P):
    return P.d_m / P.L if z < P.L else 0.0


def filter_qp(u_rl, z_e, v_e, ahead, behind, P):
    """Closed-form solution of the scalar HOCBF-CLF-QP. Returns (u, infeasible, u_clf), where u_clf is the minimizer
    before the hard (safety and input) rows are applied; u != u_clf means that a safety row was binding.
    ahead / behind: (z, v, a) of vehicle j (merge behind it) and k (merge ahead of it), or None."""
    lo, hi = P.u_min, P.u_max
    k1, k2 = P.p1 + P.p2, P.p1 * P.p2
    if ahead is not None:                              # h_m = z_j - z_e - Phi(z_e): upper bound on u (Eq. 70)
        z_j, v_j, a_j = ahead
        kap = 1.0 + dphi(z_e, P)
        h = z_j - z_e - phi(z_e, P)
        hi = min(hi, (a_j + k1 * (v_j - kap * v_e) + k2 * h) / kap)
    if behind is not None:                             # h'_m = z_e - z_k - Phi(z_k): lower bound on u
        z_k, v_k, a_k = behind
        kap = 1.0 + dphi(z_k, P)
        h = z_e - z_k - phi(z_k, P)
        lo = max(lo, kap * a_k - k1 * (v_e - kap * v_k) - k2 * h)
    hi = min(hi, P.gamma_v * (P.v_max - v_e))          # speed-limit CBFs (relative degree one)
    lo = max(lo, -P.gamma_v * (v_e - P.v_min))
    # CLF row 2(v - v_ref) u <= -c3 V + eps, softened by the slack: minimize (u-u_rl)^2 + p * max(0, a u + b)^2
    a, b = 2.0 * (v_e - P.v_ref), P.c3 * (v_e - P.v_ref) ** 2
    u = u_rl if a * u_rl + b <= 0 else (u_rl - P.p_slack * a * b) / (1.0 + P.p_slack * a * a)
    if lo > hi:                                        # infeasible: no input satisfies all hard rows
        return max(P.u_min, min(hi, P.u_max)), True, u  # fallback: respect the front (upper) bound, brake
    return min(max(u, lo), hi), False, u               # 1-D convex problem: clipping the minimizer is optimal


def admissible(z_e, v_e, ahead, behind, P):
    """Action mask over gaps: the HOCBF safe sets C_1 and C_2 (h >= 0 and psi_1 >= 0) must contain the current state
    for both barriers, otherwise Proposition 5 does not apply from this initial condition."""
    z_j, v_j, _ = ahead
    z_k, v_k, _ = behind
    h, hd = z_j - z_e - phi(z_e, P), v_j - (1 + dphi(z_e, P)) * v_e
    g, gd = z_e - z_k - phi(z_k, P), v_e - (1 + dphi(z_k, P)) * v_k
    return h >= 0 and hd + P.p1 * h >= 0 and g >= 0 and gd + P.p1 * g >= 0


def episode(policy, P, rng, use_filter=True, trace=None):
    # mainline stream: one common speed (no overtaking within the lane), random headways, front to back
    n_main = 10
    v_main = rng.uniform(19.0, 25.0)
    heads = rng.uniform(1.4, 3.0, n_main) * v_main
    z_main = 150.0 + rng.uniform(-20, 20) - np.concatenate([[0.0], np.cumsum(heads[1:])])
    speeds = np.full(n_main, v_main)
    z_e, v_e = rng.uniform(-80.0, -40.0), rng.uniform(15.0, 22.0)   # the ego starts upstream of the control zone
    stats = dict(steps=0, interventions=0, infeasible=0, collision=False, min_h=np.inf, merged=False, v_sum=0.0,
                 admissible_entry=True)
    t_e = (P.L - z_e) / max(v_e, 1.0)
    gap_times = [(P.L - 0.5 * (z_main[i] + z_main[i + 1])) / v_main for i in range(n_main - 1)]
    target = policy.choose_gap(t_e, gap_times)       # the policy's merge-order decision
    j = kk = None
    for k in range(int(P.T_max / P.dt)):
        if z_e < 0.0:                                  # upstream: no merging barriers yet
            u_rl = policy.accel(z_e, v_e, 0.5 * (z_main[target] + z_main[target + 1]), v_main)
            u = min(max(u_rl, P.u_min), P.u_max)
        else:
            if j is None:                              # zone entry: the order is now fixed by the positions
                ahead_idx = np.where(z_main > z_e)[0]
                j = int(ahead_idx[-1]) if len(ahead_idx) else None
                kk = j + 1 if j is not None and j + 1 < n_main else None
                if j is None or kk is None or not admissible(z_e, v_e, (z_main[j], v_main, 0.0), (z_main[kk], v_main, 0.0), P):
                    stats["admissible_entry"] = False
                    if j is None or kk is None:
                        break
            u_rl = policy.accel(z_e, v_e)
            ahead, behind = (z_main[j], speeds[j], 0.0), (z_main[kk], speeds[kk], 0.0)
            if use_filter:
                u, infeas, u_clf = filter_qp(u_rl, z_e, v_e, ahead, behind, P)
                stats["infeasible"] += infeas
                stats["interventions"] += abs(u - u_clf) > 1e-6
            else:
                u = min(max(u_rl, P.u_min), P.u_max)
        # exact double-integrator step (speed kept in [0, v_max] by the vehicle)
        z_e += v_e * P.dt + 0.5 * u * P.dt ** 2
        v_e = min(max(v_e + u * P.dt, 0.0), P.v_max)
        z_main = z_main + speeds * P.dt
        stats["steps"] += 1
        stats["v_sum"] += v_e
        if j is not None:
            h_m = z_main[j] - z_e - phi(z_e, P)
            h_mp = z_e - z_main[kk] - phi(z_main[kk], P)
            stats["min_h"] = min(stats["min_h"], h_m, h_mp)
            if trace is not None:
                trace.append(dict(t=round((k + 1) * P.dt, 3), z_e=round(z_e, 3), v_e=round(v_e, 3), u_rl=round(u_rl, 3),
                                  u=round(u, 3), h_m=round(h_m, 3), h_m_prime=round(h_mp, 3)))
        if z_e >= P.L and np.any((z_main >= P.L) & (np.abs(z_main - z_e) < P.veh_len)):
            stats["collision"] = True
            break
        if z_e >= P.L_end:
            stats["merged"] = True
            break
    return stats


def evaluate(policy, P, n, seed, use_filter):
    rng = np.random.default_rng(seed)
    S = [episode(policy, P, rng, use_filter) for _ in range(n)]
    steps = sum(s["steps"] for s in S)
    return dict(
        episodes=n, filter=use_filter,
        collision_rate=round(float(np.mean([s["collision"] for s in S])), 3),
        success_rate=round(float(np.mean([s["merged"] for s in S])), 3),
        mean_speed=round(sum(s["v_sum"] for s in S) / steps, 2),
        min_barrier=round(float(min(s["min_h"] for s in S)), 3),
        episodes_with_negative_barrier=int(sum(s["min_h"] < -1e-6 for s in S)),
        intervention_rate=round(sum(s["interventions"] for s in S) / steps, 3),
        infeasible_steps=int(sum(s["infeasible"] for s in S)),
        inadmissible_entries=int(sum(not s["admissible_entry"] for s in S)),
        # the guarantee (Proposition 5) applies only to episodes that enter the zone inside the HOCBF safe sets:
        admissible_min_barrier=round(float(min([s["min_h"] for s in S if s["admissible_entry"]] or [np.nan])), 3),
        admissible_infeasible_steps=int(sum(s["infeasible"] for s in S if s["admissible_entry"])))


def train_cem(P, iters=15, pop=24, elite=6, n_eval=10, seed=0):
    """Cross-entropy method over theta with the safety filter in the loop.
    Return = mean speed (halved without a completed merge) - 100 * collision - 20 * inadmissible zone entry."""
    rng = np.random.default_rng(seed)
    mu, sd = np.array([25.0, 1.0, 0.0, 0.3]), np.array([4.0, 0.6, 1.5, 0.2])
    for it in range(iters):
        th = mu + sd * rng.standard_normal((pop, 4))
        th[:, 1] = np.clip(th[:, 1], 0.1, 3.0)
        th[:, 3] = np.clip(th[:, 3], 0.0, 1.0)
        R = []
        for t in th:
            r2 = np.random.default_rng(1000 + it)
            S = [episode(Policy(t), P, r2, use_filter=True) for _ in range(n_eval)]
            R.append(np.mean([s["v_sum"] / s["steps"] * (1.0 if s["merged"] else 0.5) - 100.0 * s["collision"]
                              - 20.0 * (not s["admissible_entry"]) for s in S]))   # penalize orders the QP cannot hold
        el = th[np.argsort(R)[-elite:]]
        mu, sd = el.mean(0), el.std(0) + 1e-3
        print(f"CEM iteration {it + 1:2d}: mean elite return {np.sort(R)[-elite:].mean():6.2f}, theta {np.round(mu, 2)}")
    return Policy(mu)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--episodes", type=int, default=200)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--train", action="store_true")
    ap.add_argument("--trace", default=None, help="write one filtered and one unfiltered episode to this CSV")
    ap.add_argument("--out", default="results.json")
    a = ap.parse_args()
    P = Params()
    pol = train_cem(P) if a.train else Policy()
    res = {"policy_theta": [round(float(x), 3) for x in pol.theta],
           "with_filter": evaluate(pol, P, a.episodes, a.seed, True),
           "without_filter": evaluate(pol, P, a.episodes, a.seed, False)}
    print(json.dumps(res, indent=1))
    with open(a.out, "w") as f:
        json.dump(res, f, indent=1)
    if a.trace:
        rows = []
        for flt in (True, False):
            tr = []
            episode(pol, P, np.random.default_rng(a.seed), use_filter=flt, trace=tr)
            rows += [dict(filter=int(flt), **r) for r in tr]
        with open(a.trace, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader(); w.writerows(rows)


if __name__ == "__main__":
    main()
