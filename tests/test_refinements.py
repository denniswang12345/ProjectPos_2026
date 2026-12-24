"""Three checks added after the recorded 18-test baseline."""
import contextlib
import io
import sqlite3
import unittest
from unittest.mock import patch
from pos import SQLiteRepository, PosController, PosError, interactive

class RefinementTests(unittest.TestCase):
    def test_recorded_cli_commands_show_line_details_and_same_change(self):
        output = io.StringIO()
        commands = ['new', 'add MILK 2', 'add BREAD 1', 'total', 'pay 30.00', 'quit']
        with patch('builtins.input', side_effect=commands), contextlib.redirect_stdout(output):
            interactive(':memory:')
        text = output.getvalue()
        before_payment = text.split('Item entry ended.')[0]
        self.assertIn('Milk 1L', before_payment)
        self.assertIn('Unit price', before_payment)
        self.assertIn('Subtotal', before_payment)
        self.assertRegex(before_payment, r'MILK\s+Milk 1L\s+2\s+6\.50\s+13\.00')
        self.assertRegex(before_payment, r'BREAD\s+Bread\s+1\s+8\.00\s+8\.00')
        self.assertIn('Running total 21.00', text)
        self.assertIn('"change": "9.00"', text)
        self.assertNotIn('ERROR:', text)

    def test_second_return_line_write_failure_rolls_back_every_change(self):
        repo = SQLiteRepository(':memory:')
        try:
            repo.seed(); pos = PosController(repo)
            pos.make_new_sale(); pos.enter_item('MILK', 2); pos.enter_item('BREAD', 1)
            pos.end_sale(); sale = pos.make_cash_payment('30.00', 'sale')
            before_stock = repo.catalog()
            before_lines = repo.db.execute('SELECT * FROM sale_lines ORDER BY sku').fetchall()
            repo.db.executescript("""CREATE TRIGGER fail_second_return_line
                BEFORE INSERT ON return_lines WHEN NEW.sku='BREAD'
                BEGIN SELECT RAISE(ABORT, 'injected second-line failure'); END;""")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'injected second-line failure'):
                pos.complete_return(sale['id'], [('MILK', 1, True), ('BREAD', 1, True)], 'refund')
            self.assertEqual(before_stock, repo.catalog())
            self.assertEqual(before_lines, repo.db.execute('SELECT * FROM sale_lines ORDER BY sku').fetchall())
            for table in ('returns', 'return_lines'):
                self.assertEqual(repo.db.execute('SELECT count(*) FROM '+table).fetchone()[0], 0)
            self.assertEqual(repo.db.execute("SELECT count(*) FROM operations WHERE token='refund'").fetchone()[0], 0)
            self.assertFalse(repo.db.in_transaction)
            repo.db.execute('DROP TRIGGER fail_second_return_line')
            result = pos.complete_return(sale['id'], [('MILK', 1, True), ('BREAD', 1, True)], 'refund')
            self.assertEqual(result['cash_refund'], '14.50')
        finally:
            repo.close()

    def test_same_sale_token_cannot_pay_a_different_sale_with_same_contents(self):
        repo = SQLiteRepository(':memory:')
        try:
            repo.seed()
            pos = PosController(repo)
            pos.make_new_sale(); pos.enter_item('MILK', 1); pos.end_sale()
            first = pos.make_cash_payment('10.00', 'same-token')
            pos.make_new_sale(); pos.enter_item('MILK', 1); pos.end_sale()
            with self.assertRaisesRegex(PosError, 'different request'):
                pos.make_cash_payment('10.00', 'same-token')
            self.assertEqual(pos.current_sale.state, 'ENDED')
            rows = repo.db.execute('SELECT id,total,paid FROM sales').fetchall()
            self.assertEqual(rows, [(first['id'], 650, 1000)])
            self.assertEqual(repo.db.execute("SELECT stock FROM products WHERE sku='MILK'").fetchone()[0], 19)
        finally:
            repo.close()
