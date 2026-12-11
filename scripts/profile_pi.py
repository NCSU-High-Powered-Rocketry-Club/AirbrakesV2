"""Profile a complete mock replay on a Raspberry Pi.

Run this script on each Pi with the same launch file and compare the reported
elapsed time or the generated cProfile files.
"""

import argparse
import cProfile
import platform
import pstats
import sys
import sysconfig
import time
from pathlib import Path

from airbrakes.main import run_flight


def parse_args() -> argparse.Namespace:
	"""Parse profiler-specific command-line arguments."""
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument(
		"--path",
		type=Path,
		default=Path("launch_data/purple_launch.csv"),
		help="Launch data file to replay (default: launch_data/purple_launch.csv).",
	)
	parser.add_argument(
		"--output",
		type=Path,
		default=Path(".benchmarks/profile_pi.prof"),
		help="cProfile output file (default: .benchmarks/profile_pi.prof).",
	)
	parser.add_argument(
		"--limit",
		type=int,
		default=20,
		help="Number of functions to show in the summary (default: 20).",
	)
	return parser.parse_args()


def print_metadata(path: Path, elapsed_seconds: float) -> None:
	"""Print identifying information needed to compare Pi runs."""
	gil_disabled = sysconfig.get_config_var("Py_GIL_DISABLED")
	print(f"Python: {platform.python_version()} ({platform.python_implementation()})")
	print(f"Platform: {platform.platform()}")
	print(f"Machine: {platform.machine()} ({platform.processor() or 'unknown processor'})")
	print(f"GIL disabled build: {bool(gil_disabled)}")
	print(f"Elapsed seconds: {elapsed_seconds:.3f}")
	print(f"Profile: {path}")


def main() -> None:
	"""Run and summarize one non-interactive mock replay."""
	args = parse_args()
	if not args.path.is_file():
		raise SystemExit(f"Launch data file does not exist: {args.path}")
	if args.limit < 1:
		raise SystemExit("--limit must be at least 1")

	flight_args = argparse.Namespace(
		mode="mock",
		debug=True,
		verbose=False,
		real_servo=False,
		keep_log_file=False,
		fast_replay=True,
		path=args.path,
	)

	profiler = cProfile.Profile()
	start = time.perf_counter()
	profiler.enable()
	try:
		run_flight(flight_args)
	finally:
		profiler.disable()
	elapsed_seconds = time.perf_counter() - start

	args.output.parent.mkdir(parents=True, exist_ok=True)
	profiler.dump_stats(args.output)
	print_metadata(args.output, elapsed_seconds)
	print(f"\nTop {args.limit} functions by cumulative time:")
	pstats.Stats(profiler).strip_dirs().sort_stats("cumulative").print_stats(args.limit)


if __name__ == "__main__":
	main()
