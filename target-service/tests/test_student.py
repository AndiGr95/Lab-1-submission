import unittest
from decimal import Decimal
from orders.pricing import quote

class TestStudent(unittest.TestCase):
    def test_two_lines(self):
        lines = [
            {"unit_price": Decimal("19.995"), "quantity": 3},
            {"unit_price": Decimal("45.50"), "quantity": 1}
        ]
        discount = Decimal("0.15")
        expected_subtotal = Decimal("105.49")
        expected_shipping = Decimal("5.00")
        expected_total = Decimal("94.67")
        result = quote(lines, discount)
        self.assertEqual(result["subtotal"], expected_subtotal)
        self.assertEqual(result["shipping"], expected_shipping)
        self.assertEqual(result["total"], expected_total)

if __name__ == '__main__':
    unittest.main()