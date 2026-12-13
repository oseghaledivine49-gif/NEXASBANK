import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import ledger


class LedgerExtensionTests(unittest.TestCase):
    def test_valid_transfer_is_accepted(self) -> None:
        self.assertIsNone(ledger.validate_transfer(100, 100))

    def test_non_positive_transfer_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Amount must be positive"):
            ledger.validate_transfer(0, 100)

    def test_insufficient_balance_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Insufficient funds"):
            ledger.validate_transfer(101, 100)

    def test_transfer_flow_returns_422_without_writing_transfer(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "DB_PATH", Path(directory) / "test.sqlite3"):
                app.initialize_database()
                app.create_account_record(
                    app.AccountCreate(
                        account_id="test-source",
                        opening_balance_kobo=100,
                    )
                )
                request = app.TransferRequest(
                    source_account_id="test-source",
                    destination_account_id="test-external",
                    amount_kobo=101,
                    idempotency_key="test-insufficient-0001",
                )

                with self.assertRaises(app.HTTPException) as error:
                    app.process_transfer(request)

                self.assertEqual(error.exception.status_code, 422)
                self.assertEqual(error.exception.detail, "Insufficient funds")
                with app.database() as connection:
                    transfer_count = connection.execute(
                        "SELECT COUNT(*) FROM transfers"
                    ).fetchone()[0]
                    balance = connection.execute(
                        "SELECT balance_kobo FROM accounts WHERE account_id = ?",
                        ("test-source",),
                    ).fetchone()[0]
                self.assertEqual(transfer_count, 0)
                self.assertEqual(balance, 100)


if __name__ == "__main__":
    unittest.main()
