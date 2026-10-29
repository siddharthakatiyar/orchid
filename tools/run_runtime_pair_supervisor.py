"""Fixed Phase 2D3.3 entry point for the existing one-step supervisor controller."""
from pathlib import Path
from tools.run_first_contact_supervisor import run

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('proofs_root', type=Path)
    args = parser.parse_args()
    run(args.root, args.proofs_root, runtime_pair=True)
