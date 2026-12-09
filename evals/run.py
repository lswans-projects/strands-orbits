"""Run all 44 attack evals through Strands Evals and exit nonzero on failure."""

from evals.strands_adapter import run_all


def main() -> int:
    report = run_all()
    report.display()
    return 0 if all(report.test_passes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
