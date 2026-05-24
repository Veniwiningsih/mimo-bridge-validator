#!/usr/bin/env python3
"""MiMo Bridge Validator - Cross-chain bridge transaction validation."""

import json
import hashlib
import logging
import sqlite3
import time
from typing import Dict, List, Optional
from dataclasses import dataclass, asdict

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("bridge-validator")


@dataclass
class BridgeMessage:
    source_chain: str
    dest_chain: str
    sender: str
    recipient: str
    amount: float
    token: str
    nonce: int
    timestamp: int
    message_hash: str = ""

    def __post_init__(self):
        if not self.message_hash:
            data = f"{self.source_chain}:{self.dest_chain}:{self.sender}:{self.recipient}:{self.amount}:{self.nonce}"
            self.message_hash = hashlib.sha256(data.encode()).hexdigest()


@dataclass
class ValidationResult:
    valid: bool
    message_hash: str
    checks: Dict[str, bool]
    errors: List[str]
    timestamp: int = 0

    @property
    def score(self) -> int:
        return sum(1 for v in self.checks.values() if v)

    @property
    def total_checks(self) -> int:
        return len(self.checks)


class BridgeValidator:
    def __init__(self, db_path: str = "bridge_validator.db"):
        self.processed: Dict[str, BridgeMessage] = {}
        self.nonce_tracker: Dict[str, int] = {}
        self.validation_log: List[ValidationResult] = []
        self.db_path = db_path
        self.chain_configs = {
            "ethereum": {"chain_id": 1, "finality_blocks": 12, "avg_block_time": 12},
            "arbitrum": {"chain_id": 42161, "finality_blocks": 1, "avg_block_time": 0.25},
            "optimism": {"chain_id": 10, "finality_blocks": 1, "avg_block_time": 2},
            "polygon": {"chain_id": 137, "finality_blocks": 256, "avg_block_time": 2},
            "bsc": {"chain_id": 56, "finality_blocks": 15, "avg_block_time": 3},
            "avalanche": {"chain_id": 43114, "finality_blocks": 1, "avg_block_time": 2},
        }
        self._init_db()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS messages (
                message_hash TEXT PRIMARY KEY, source_chain TEXT, dest_chain TEXT,
                sender TEXT, recipient TEXT, amount REAL, token TEXT,
                nonce INTEGER, timestamp INTEGER, validated_at INTEGER
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS validations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_hash TEXT, valid BOOLEAN, checks TEXT,
                errors TEXT, timestamp INTEGER
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS nonces (
                key TEXT PRIMARY KEY, nonce INTEGER
            )""")

    def validate_message(self, msg: BridgeMessage) -> ValidationResult:
        checks = {}
        errors = []
        now = int(time.time())

        checks["source_chain_supported"] = msg.source_chain in self.chain_configs
        if not checks["source_chain_supported"]:
            errors.append(f"Unsupported source chain: {msg.source_chain}")

        checks["dest_chain_supported"] = msg.dest_chain in self.chain_configs
        if not checks["dest_chain_supported"]:
            errors.append(f"Unsupported dest chain: {msg.dest_chain}")

        checks["cross_chain"] = msg.source_chain != msg.dest_chain
        if not checks["cross_chain"]:
            errors.append("Source and dest must be different")

        checks["valid_amount"] = msg.amount > 0
        if not checks["valid_amount"]:
            errors.append("Amount must be positive")

        checks["valid_sender"] = len(msg.sender) >= 10
        checks["valid_recipient"] = len(msg.recipient) >= 10
        if not checks["valid_sender"]:
            errors.append("Invalid sender address")
        if not checks["valid_recipient"]:
            errors.append("Invalid recipient address")

        key = f"{msg.sender}:{msg.source_chain}:{msg.dest_chain}"
        expected_nonce = self.nonce_tracker.get(key, 0)
        checks["nonce_valid"] = msg.nonce == expected_nonce
        if not checks["nonce_valid"]:
            errors.append(f"Invalid nonce: expected {expected_nonce}, got {msg.nonce}")

        checks["not_duplicate"] = msg.message_hash not in self.processed
        if not checks["not_duplicate"]:
            errors.append("Duplicate message")

        checks["timestamp_valid"] = 0 < msg.timestamp <= now + 300
        if not checks["timestamp_valid"]:
            errors.append("Invalid timestamp")

        checks["amount_reasonable"] = msg.amount < 1e15
        if not checks["amount_reasonable"]:
            errors.append("Amount exceeds maximum")

        valid = all(checks.values())
        result = ValidationResult(
            valid=valid, message_hash=msg.message_hash,
            checks=checks, errors=errors, timestamp=now,
        )

        self.validation_log.append(result)

        if valid:
            self.processed[msg.message_hash] = msg
            self.nonce_tracker[key] = expected_nonce + 1
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO messages VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (msg.message_hash, msg.source_chain, msg.dest_chain, msg.sender,
                     msg.recipient, msg.amount, msg.token, msg.nonce, msg.timestamp, now)
                )
                conn.execute(
                    "INSERT INTO validations (message_hash, valid, checks, errors, timestamp) VALUES (?,?,?,?,?)",
                    (msg.message_hash, valid, json.dumps(checks), json.dumps(errors), now)
                )
                conn.execute(
                    "INSERT OR REPLACE INTO nonces VALUES (?,?)", (key, expected_nonce + 1)
                )
            logger.info(f"VALID: {msg.message_hash[:16]}... ({msg.source_chain} → {msg.dest_chain})")
        else:
            logger.warning(f"INVALID: {errors}")

        return result

    def get_stats(self) -> Dict:
        total = len(self.validation_log)
        passed = sum(1 for v in self.validation_log if v.valid)
        with sqlite3.connect(self.db_path) as conn:
            msg_count = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            chain_pairs = dict(conn.execute(
                "SELECT source_chain || ' → ' || dest_chain, COUNT(*) FROM messages GROUP BY source_chain, dest_chain"
            ).fetchall())
        return {
            "total_validations": total,
            "passed": passed,
            "failed": total - passed,
            "success_rate": f"{passed / total:.2%}" if total > 0 else "N/A",
            "unique_messages": msg_count,
            "chain_pairs": chain_pairs,
            "supported_chains": list(self.chain_configs.keys()),
        }


def main():
    import argparse
    parser = argparse.ArgumentParser(description="MiMo Bridge Validator")
    parser.add_argument("--validate", nargs=6, metavar=("SRC", "DST", "FROM", "TO", "AMOUNT", "TOKEN"))
    parser.add_argument("--stats", action="store_true")
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--db", default="bridge_validator.db")
    args = parser.parse_args()

    validator = BridgeValidator(db_path=args.db)

    if args.validate:
        src, dst, frm, to, amount, token = args.validate
        msg = BridgeMessage(
            source_chain=src, dest_chain=dst, sender=frm, recipient=to,
            amount=float(amount), token=token, nonce=0, timestamp=int(time.time())
        )
        result = validator.validate_message(msg)
        print(f"Result: {'PASS' if result.valid else 'FAIL'} ({result.score}/{result.total_checks})")
        if result.errors:
            print(f"Errors: {result.errors}")
    elif args.test:
        test_cases = [
            BridgeMessage("ethereum", "arbitrum", "0xSender1234567890", "0xRecipient0987654321", 1.5, "ETH", 0, int(time.time())),
            BridgeMessage("ethereum", "optimism", "0xSender1234567890", "0xRecipient0987654321", 100, "USDC", 0, int(time.time())),
            BridgeMessage("ethereum", "ethereum", "0xSender1234567890", "0xRecipient0987654321", 1, "ETH", 0, int(time.time())),
        ]
        for msg in test_cases:
            result = validator.validate_message(msg)
            print(f"{msg.source_chain} → {msg.dest_chain}: {'PASS' if result.valid else 'FAIL'} ({result.score}/{result.total_checks})")
    elif args.stats:
        print(json.dumps(validator.get_stats(), indent=2))
    else:
        print("MiMo Bridge Validator")
        print(f"Supported chains: {', '.join(validator.chain_configs.keys())}")
        print(json.dumps(validator.get_stats(), indent=2))


if __name__ == "__main__":
    main()
