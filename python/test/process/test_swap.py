# ─────────────────────────────────────────────────────────────────────────────
# Apache 2.0 License (DeFiPy)
# ─────────────────────────────────────────────────────────────────────────────
# Copyright 2023–2025 Ian Moore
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

import sys, os, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)).split('/python/')[0])

from python.prod.erc import ERC20
from python.prod.vault import StableswapVault
from python.prod.cst.factory import StableswapFactory
from python.prod.utils.data import StableswapExchangeData
from python.prod.process.join import Join
from python.prod.process.swap import Swap

USER = 'user0'
AMPL = 200


def setup_stableswap_lp(fee=None):
    usdc = ERC20("USDC", "0x01", 6)
    usdc.deposit(USER, 10000)
    dai = ERC20("DAI", "0x02", 18)
    dai.deposit(USER, 10000)

    vault = StableswapVault()
    vault.add_token(usdc)
    vault.add_token(dai)

    factory = StableswapFactory("Stableswap factory", "0x3")
    exch_data = StableswapExchangeData(vault=vault, symbol="CST", address="0x011", fee=fee)
    lp = factory.deploy(exch_data)
    Join().apply(lp, USER, AMPL)
    return lp, usdc, dai


class TestSwap(unittest.TestCase):

    def setUp(self):
        self.lp, self.usdc, self.dai = setup_stableswap_lp()

    def test_swap_usdc_for_dai_positive(self):
        out = Swap().apply(self.lp, self.usdc, self.dai, USER, 100)
        self.assertGreater(out['tkn_out_amt'], 0)

    def test_swap_near_peg_low_slippage(self):
        out = Swap().apply(self.lp, self.usdc, self.dai, USER, 100)
        self.assertAlmostEqual(out['tkn_out_amt'], 100, delta=1.0)

    def test_swap_fee_charged(self):
        out = Swap().apply(self.lp, self.usdc, self.dai, USER, 100)
        self.assertGreater(out['tkn_in_fee'], 0)

    def test_swap_dai_for_usdc(self):
        out = Swap().apply(self.lp, self.dai, self.usdc, USER, 100)
        self.assertGreater(out['tkn_out_amt'], 0)

    def test_swap_large_amount_higher_slippage(self):
        lp1, usdc1, dai1 = setup_stableswap_lp()
        out_small = Swap().apply(lp1, usdc1, dai1, USER, 100)
        slippage_small = abs(100 - out_small['tkn_out_amt']) / 100

        lp2, usdc2, dai2 = setup_stableswap_lp()
        out_large = Swap().apply(lp2, usdc2, dai2, USER, 5000)
        slippage_large = abs(5000 - out_large['tkn_out_amt']) / 5000

        self.assertGreater(slippage_large, slippage_small)

    def test_swap_usdc_reserve_increases(self):
        reserve_before = self.lp.get_reserve(self.usdc)
        Swap().apply(self.lp, self.usdc, self.dai, USER, 100)
        reserve_after = self.lp.get_reserve(self.usdc)
        self.assertGreater(reserve_after, reserve_before)

    def test_swap_dai_reserve_decreases(self):
        reserve_before = self.lp.get_reserve(self.dai)
        Swap().apply(self.lp, self.usdc, self.dai, USER, 100)
        reserve_after = self.lp.get_reserve(self.dai)
        self.assertLess(reserve_after, reserve_before)



class TestSwapFee(unittest.TestCase):

    def test_default_fee_is_unchanged(self):
        lp, usdc, dai = setup_stableswap_lp()
        self.assertEqual(lp.fee, 0.0001)
        Swap().apply(lp, usdc, dai, USER, 100)
        self.assertEqual(lp.math_pool.fee, 1000000)

    def test_swap_uses_the_pool_fee(self):
        # The fee is taken from the output, so it scales the fee-free amount.
        lp, usdc, dai = setup_stableswap_lp(0)
        free = Swap().apply(lp, usdc, dai, USER, 1000)['tkn_out_amt']
        for fee in (0.0001, 0.0004, 0.01):
            lp, usdc, dai = setup_stableswap_lp(fee)
            out = Swap().apply(lp, usdc, dai, USER, 1000)
            self.assertAlmostEqual(out['tkn_out_amt'], free * (1 - fee), places=9)

    def test_fee_reaches_the_pool_math_exactly(self):
        # Curve stores the fee as an integer out of 10**10.
        for raw in (0, 1, 1000000, 3999999, 4000000, 5 * 10**9):
            lp, _, _ = setup_stableswap_lp(raw / 10**10)
            self.assertEqual(lp.math_pool.fee, raw)

    def test_fee_must_be_a_fraction(self):
        for fee in (-0.1, 1, 4000000):
            with self.assertRaises(ValueError):
                setup_stableswap_lp(fee)

if __name__ == '__main__':
    unittest.main()
