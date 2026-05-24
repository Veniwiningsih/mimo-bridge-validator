# MiMo Bridge Validator

Cross-chain bridge transaction validation tool. Built with **MiMo V2.5**.

## Features

- Multi-chain validation (Ethereum, Arbitrum, Optimism, Polygon, BSC, Avalanche)
- Nonce tracking and deduplication
- 10-point validation checklist
- SQLite audit log
- Chain pair statistics

## Usage

```bash
python validator.py --test
python validator.py --validate ethereum arbitrum 0xFrom 0xTo 1.5 ETH
python validator.py --stats
```

## License

MIT
