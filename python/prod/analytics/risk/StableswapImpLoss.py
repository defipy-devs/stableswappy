# ─────────────────────────────────────────────────────────────────────────────
# Apache 2.0 License (DeFiPy)
# ─────────────────────────────────────────────────────────────────────────────
# Copyright 2023–2026 Ian Moore
# Email: defipy.devs@gmail.com
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License

# Bisection steps when inverting ε given δ; enough to exhaust a float.
_BISECT_ITER = 100

# Reachability bound on |ε|. Any price in (0, 1] has a solution on the
# invariant, but near |ε| = 1 one side of the pool is all but drained:
# at 0.95 it holds 2.5% of the balances. Prices past that are reported
# as unreachable.
_EPSILON_MAX = 0.95


class DepegUnreachableError(ValueError):
    """Raised when the requested alpha (or equivalently, depeg magnitude)
    cannot be reached by the pool — i.e. the arbitrage required to push
    the internal price to the target would need to drain the pool beyond
    the safe |ε| < 0.95 bound.

    Inherits from ValueError so callers who don't care about the
    distinction can catch ValueError and move on.

    Attributes
    ----------
    alpha : float
        The requested price ratio that couldn't be reached.
    A : float
        The amplification coefficient at which the request was made
        (higher A → less reachable at the same alpha).
    max_reachable_delta : float, optional
        If computable, the largest |1 - alpha| magnitude this pool
        can actually reach. None when not computable cheaply.
    """

    def __init__(self, alpha, A, max_reachable_delta = None):
        self.alpha = alpha
        self.A = A
        self.max_reachable_delta = max_reachable_delta
        msg = (
            "StableswapImpLoss: alpha={:.6f} is unreachable at A={}. "
            "The pool's arbitrage-equilibrium price cannot reach this "
            "value without draining the pool past |ε|=0.95."
        ).format(alpha, A)
        if max_reachable_delta is not None:
            msg += " Max reachable |1-alpha| ≈ {:.4f}.".format(
                max_reachable_delta
            )
        super().__init__(msg)


class StableswapImpLoss:

    """ Impermanent loss for a 2-asset Curve-style stableswap pool.

        Mirrors the shape of uniswappy.analytics.risk.UniswapImpLoss and
        balancerpy.analytics.risk.BalancerImpLoss: construct with
        (lp, lp_init_amt), then call .apply() for live pool state or
        .calc_iloss(alpha) for what-if scenarios.

        Math
        ----
        The pool's swap math (StableswapPoolMath) uses A·n, so for two
        assets the invariant is

            Ann·(x + y) + D = Ann·D + D³/(4xy),   Ann = 2A

        (the whitepaper's 4A is a different convention for A). With
        x the heavier side, ε = (x - y)/(x + y) and u = (x + y)/D - 1,
        this becomes a cubic for u:

            (1 - ε²)·(Ann·u·(1 + u)² + 2u + u²) = ε²

        and the marginal price gives the depeg, exactly:

            δ = 1 - dydx = (x - y) / (x·(4·Ann·x·y² / D³ + 1))

        δ rises with ε, so ε follows from δ by bisection. IL is then
        the LP/hold value difference, from a balanced entry:

            v_LP   = D · (1 + u) · (1 - δ(1 + ε) / 2)
            v_hold = D · (1 - δ / 2)
            IL     = (v_LP - v_hold) / v_hold

        The alpha / delta convention
        ----------------------------
        `alpha` is the standard IL-world convention — ratio of
        current-to-entry price of one asset in terms of the other.
        For stableswap, the two assets are nominally pegged (entry
        price ≈ 1), so `alpha` directly represents where the
        depegged asset sits relative to peg. `delta = 1 - alpha` is
        the depeg magnitude.

        One asset at alpha > 1 is the other at 1/alpha, and IL does
        not depend on which one is the numeraire, so
        IL(alpha) == IL(1/alpha). (IL(2 - alpha) is close to that
        near the peg, but not equal.)

        The "strong negative convexity" property
        ----------------------------------------
        A surprising consequence of this math, emphasized in
        Cintra & Holloway (2023) "Detecting Depegs": at high A,
        stableswap pools exhibit LARGER absolute IL than a V2
        constant-product pool at the same alpha, not smaller. The
        flat curve forces arbitrageurs to drain substantial balance
        to move dydx even a little; once they do, the LP holds a
        skewed composition. The marketing line "stableswap protects
        LPs from IL" is true per unit of trading volume (small dydx
        change per dollar traded) but misleading per unit of price
        deviation. This class reports the per-alpha IL — the
        quantity that matters in a depeg event.

        Reachability
        ------------
        At high A the price barely moves until the pool is nearly
        drained: at A=2000, alpha = 0.90 already needs |ε| > 0.95.
        The class raises DepegUnreachableError past |ε| = 0.95.
        Callers who want to tolerate unreachability can catch
        ValueError (which DepegUnreachableError inherits from).

        Scope limits
        ------------
        - 2-asset pools only in v1. Balancer-style N-asset
          generalization is a natural next iteration.
        - Balanced entry. The hold side is an equal amount of each
          asset, whatever the pool's state at construction.
        - Fee exclusion. IL is computed from price divergence
          alone — accumulated fees are not netted in. Matches the
          UniswapImpLoss / BalancerImpLoss convention.
    """

    def __init__(self, lp, lp_init_amt):

        """ __init__

            Parameters
            ----------
            lp : StableswapExchange
                The pool. Must have been joined (math_pool initialized).
                Must be 2-asset; N>2 raises ValueError.
            lp_init_amt : float
                LP tokens held by this position, in human units.
                Must be > 0.

            Raises
            ------
            ValueError
                If lp_init_amt <= 0, the pool is not joined, or N != 2.
        """

        if lp_init_amt <= 0:
            raise ValueError(
                "StableswapImpLoss: lp_init_amt must be > 0; "
                "got {}".format(lp_init_amt)
            )

        if lp.math_pool is None:
            raise ValueError(
                "StableswapImpLoss: pool has not been joined "
                "(math_pool is None)."
            )

        n_assets = lp.math_pool.n
        if n_assets != 2:
            raise ValueError(
                "StableswapImpLoss: only 2-asset pools supported "
                "in v1; got N={}. N>2 extension is a future "
                "iteration.".format(n_assets)
            )

        self.lp = lp
        self.lp_init = lp_init_amt
        self.A = lp.math_pool.A
        self.n_assets = n_assets

        # Pool invariant D in human units, via balanced-pool
        # approximation D ≈ x + y at entry. Matches AssessDepegRisk.
        tkn_names = list(lp.tkn_reserves.keys())
        self.token_names = tkn_names
        decimal_balances = lp.math_pool.balances
        token_decimals = lp.tkn_decimals
        entry_balances_human = [
            lp.dec2amt(decimal_balances[i], token_decimals[tkn_names[i]])
            for i in range(n_assets)
        ]
        self.D = sum(entry_balances_human)

        # LP's fractional share of the total pool supply.
        lp_amt_dec = lp.amt2dec(lp_init_amt, 18)
        total_supply_dec = lp.math_pool.tokens
        self.lp_share_frac = (
            lp_amt_dec / total_supply_dec
            if total_supply_dec > 0 else 0.0
        )

        # Per-token entry amounts at the LP's share — "hold"
        # counterfactual amounts.
        self.entry_balances = entry_balances_human
        self.per_token_init = [
            b * self.lp_share_frac for b in entry_balances_human
        ]

    def calc_iloss(self, alpha):

        """ calc_iloss

            Stableswap IL at price ratio alpha.

            Parameters
            ----------
            alpha : float
                Price ratio of the depegged asset vs its peg. Must be
                > 0. IL(alpha) == IL(1/alpha).

            Returns
            -------
            float
                IL as a fraction: 0.0 at alpha=1, negative otherwise.

            Raises
            ------
            ValueError
                If alpha <= 0.
            DepegUnreachableError
                If the pool cannot reach the arbitrage equilibrium
                implied by alpha without draining past |ε| = 0.95.
        """

        if alpha <= 0:
            raise ValueError(
                "StableswapImpLoss.calc_iloss: alpha must be > 0; "
                "got {}".format(alpha)
            )

        # Above peg, the other asset is the one below it, at 1/alpha.
        delta = 1.0 - alpha if alpha <= 1 else 1.0 - 1.0 / alpha

        # Exact peg case — nothing to invert.
        if delta == 0.0:
            return 0.0

        epsilon = self._solve_epsilon(delta)
        if epsilon is None:
            raise DepegUnreachableError(
                alpha = alpha, A = self.A,
                max_reachable_delta = self._max_reachable_delta(),
            )

        # (v_LP - v_hold) / v_hold with the 1's cancelled by hand, so that
        # small losses keep their digits.
        u = self._solve_u(epsilon)
        v_diff = u * (1 - delta * (1 + epsilon) / 2) - delta * epsilon / 2
        return v_diff / (1 - delta / 2)

    def calc_iloss_at_delta(self, delta):

        """ calc_iloss_at_delta

            Convenience wrapper: compute IL at depeg magnitude δ rather
            than at a price ratio alpha. Internally translates to
            calc_iloss(1 - delta).

            Parameters
            ----------
            delta : float
                Depeg magnitude. Must be in (0, 1). Use this when
                the natural framing is "how much did it move off
                peg" rather than "where is the price now."

            Returns
            -------
            float
                IL as a fraction.

            Raises
            ------
            ValueError
                If delta outside (0, 1).
            DepegUnreachableError
                If the resulting alpha is unreachable.
        """

        if not (0 < delta < 1):
            raise ValueError(
                "StableswapImpLoss.calc_iloss_at_delta: delta must "
                "be in (0, 1); got {}".format(delta)
            )
        return self.calc_iloss(1.0 - delta)

    def apply(self):

        """ apply

            Compute IL at the pool's current state.

            Reads dydx from the math pool to derive the implied
            price ratio, then returns IL at that alpha. Useful for
            "what's my IL right now" calls after the pool has seen
            trading activity.

            Returns
            -------
            float
                IL as a fraction. 0.0 at a perfectly-balanced pool.

            Raises
            ------
            DepegUnreachableError
                If the pool's current state implies an alpha past
                the reachability bound. Shouldn't occur for
                self-consistent math_pool states but is theoretically
                possible and caught cleanly.
        """

        # dydx (without fee) gives the marginal ratio at index 0
        # per unit of index 1. For a balanced pool this ~ 1.0; for
        # a depegged pool it drifts from 1.0 by δ.
        dydx = self.lp.math_pool.dydx(0, 1, use_fee = False)
        if dydx <= 0:
            return 0.0

        return self.calc_iloss(dydx)

    def hold_value(self):

        """ hold_value

            Counterfactual: value if the caller had held their entry
            tokens instead of LPing. Denominated at peg (1:1 across
            assets), so this equals the sum of per-token entry amounts.

            Returns
            -------
            float
                Hold value in peg-numeraire units (== sum of
                per_token_init).
        """

        return sum(self.per_token_init)

    # ─── Internal helpers ──────────────────────────────────────────────

    def _solve_u(self, epsilon):

        """u = (x + y)/D - 1 at imbalance ε, from the invariant.

        Newton from ε² / ((Ann + 2)(1 - ε²)), which is never below the
        root. The left side is increasing and convex, so the steps only
        go down.
        """

        Ann = self.A * self.n_assets
        k = 1 - epsilon ** 2
        u = epsilon ** 2 / ((Ann + 2) * k)
        for _ in range(_BISECT_ITER):
            f = k * (Ann * u * (1 + u) ** 2 + 2 * u + u ** 2) - epsilon ** 2
            df = k * (Ann * (1 + u) * (1 + 3 * u) + 2 + 2 * u)
            u_new = u - f / df
            if u_new >= u:
                break
            u = u_new
        return u

    def _delta_at(self, epsilon):

        """Depeg δ = 1 - dydx of the pool at imbalance ε."""

        Ann = self.A * self.n_assets
        S = 1 + self._solve_u(epsilon)
        x = S * (1 + epsilon) / 2
        y = S * (1 - epsilon) / 2
        return (x - y) / (x * (4 * Ann * x * y ** 2 + 1))

    def _solve_epsilon(self, delta):

        """Imbalance ε at which the pool's marginal price is 1 - δ.

        Returns None if that takes |ε| past the reachability bound.

        Parameters
        ----------
        delta : float
            Depeg magnitude, in (0, 1).

        Returns
        -------
        float or None
        """

        if delta > self._max_reachable_delta():
            return None

        lo, hi = 0.0, _EPSILON_MAX
        for _ in range(_BISECT_ITER):
            mid = (lo + hi) / 2
            if mid == lo or mid == hi:
                break
            if self._delta_at(mid) < delta:
                lo = mid
            else:
                hi = mid
        return hi

    def _max_reachable_delta(self):

        """Depeg δ at the reachability bound |ε| = 0.95."""

        return self._delta_at(_EPSILON_MAX)
