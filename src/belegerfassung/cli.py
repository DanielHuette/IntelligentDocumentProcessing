from __future__ import annotations

import argparse
import json
import logging
import sys
from decimal import Decimal
from pathlib import Path

from belegerfassung.benchmark import run_system, spent_usd
from belegerfassung.config import Settings
from belegerfassung.corpus import generate_corpus, load_corpus, write_corpus
from belegerfassung.corpus.files import write_files
from belegerfassung.corpus.stacks import (
    load_stacks,
    measurement_stacks,
    write_stacks,
)
from belegerfassung.deploy import deploy, write_status
from belegerfassung.domain import LabeledDocument
from belegerfassung.errors import BelegerfassungError
from belegerfassung.quality import load_baseline, measure, save_baseline, verify
from belegerfassung.report import evaluate, systems_with_answers, write_report
from belegerfassung.stack_measurement import (
    STACK_SYSTEMS,
    evaluate_stacks,
    run_stacks,
    write_stack_summary,
)
from belegerfassung.stack_measurement import spent_usd as stack_spent_usd
from belegerfassung.systems import (
    ANTHROPIC,
    OPENROUTER,
    SYSTEMS,
    SYSTEMS_BY_KEY,
    Clients,
    SystemSpec,
)
from belegerfassung.workflow import build_workflows

logger = logging.getLogger("belegerfassung")

CORPUS = Path("data/corpus.jsonl")
FILES = Path("data/files")
QUALITY_PACK = Path("data/quality.jsonl")
QUALITY_BASELINE = Path("results/quality_baseline.json")
RESULTS = Path("results")
WORKFLOWS = Path("n8n")
STACKS = Path("data/stacks.jsonl")
STACK_FILES = Path("data/stacks")
STACK_RESULTS = Path("results/stapel")
QUALITY_PACK_SIZE = 50
QUALITY_PACK_SEED = 3030


def _settings(env_file: Path) -> Settings:
    return Settings(_env_file=env_file)


def _select(names: str) -> list[SystemSpec]:
    if names == "all":
        return list(SYSTEMS)
    keys = names.split(",")
    unknown = [key for key in keys if key not in SYSTEMS_BY_KEY]
    if unknown:
        raise BelegerfassungError(
            f"unknown systems: {', '.join(unknown)}; choose from {', '.join(SYSTEMS_BY_KEY)}"
        )
    return [SYSTEMS_BY_KEY[key] for key in keys]


def _corpus(path: Path) -> list[LabeledDocument]:
    if not path.exists():
        raise BelegerfassungError(
            f"{path} does not exist; create it with "
            "'belegerfassung corpus' or 'belegerfassung quality-pack'"
        )
    return list(load_corpus(path))


def cmd_corpus(args: argparse.Namespace) -> None:
    documents = generate_corpus(args.size, args.seed)
    write_corpus(documents, args.out)
    files = write_files(documents, args.files)
    print(f"{len(documents)} documents written to {args.out}, {files} files to {args.files}")


def cmd_quality_pack(args: argparse.Namespace) -> None:
    write_corpus(generate_corpus(QUALITY_PACK_SIZE, QUALITY_PACK_SEED), args.out)
    print(f"{QUALITY_PACK_SIZE} documents written to {args.out}")


def cmd_benchmark(args: argparse.Namespace) -> None:
    specs = _select(args.systems)
    corpus = _corpus(args.corpus)[: args.limit or None]
    clients = Clients(_settings(args.env_file))
    raw = args.results / "raw"
    anthropic_budget = Decimal(args.anthropic_budget)
    openrouter_reserve = Decimal(args.openrouter_reserve)
    money_left = {
        ANTHROPIC: lambda: anthropic_budget - spent_usd(raw, ANTHROPIC),
        OPENROUTER: lambda: clients.openrouter().remaining_usd() - openrouter_reserve,
    }
    try:
        for spec in specs:
            answered = run_system(
                spec,
                corpus,
                args.files,
                clients,
                raw,
                concurrency=args.concurrency,
                money_left=money_left[spec.provider],
            )
            print(f"{spec.key}: {answered} documents answered")
    finally:
        clients.close()


def cmd_report(args: argparse.Namespace) -> None:
    corpus = _corpus(args.corpus)
    raw = args.results / "raw"
    singles, combinations = evaluate(systems_with_answers(raw), corpus, raw)
    spending = {provider: str(spent_usd(raw, provider)) for provider in (ANTHROPIC, OPENROUTER)}
    write_report(singles, combinations, corpus, spending, args.results)
    print((args.results / "benchmark.md").read_text(encoding="utf-8"))


def cmd_stacks(args: argparse.Namespace) -> None:
    stacks = measurement_stacks()
    write_stacks(stacks, args.out, args.files)
    pages = sum(len(stack.pages) for stack in stacks)
    print(f"{len(stacks)} stacks with {pages} pages written to {args.out} and {args.files}")


def cmd_stack_benchmark(args: argparse.Namespace) -> None:
    keys = args.systems.split(",")
    unknown = [key for key in keys if key not in STACK_SYSTEMS]
    if unknown:
        raise BelegerfassungError(
            f"unknown systems: {', '.join(unknown)}; choose from {', '.join(STACK_SYSTEMS)}"
        )
    stacks = load_stacks(args.corpus)
    clients = Clients(_settings(args.env_file))
    raw = args.results / "raw"
    try:
        for key in keys:
            answered = run_stacks(
                SYSTEMS_BY_KEY[key],
                stacks,
                args.files,
                clients,
                raw,
                budget_usd=Decimal(args.budget),
            )
            print(f"{key}: {answered} stacks answered")
    finally:
        clients.close()


def cmd_stack_report(args: argparse.Namespace) -> None:
    raw = args.results / "raw"
    metrics = evaluate_stacks(load_stacks(args.corpus), raw)
    write_stack_summary(metrics, stack_spent_usd(raw), args.results / "summary.json")
    for entry in metrics:
        print(
            f"{entry.label}: {entry.outcome_correct}/{entry.documents} right, "
            f"{entry.split_correct} split right, {entry.wrongly_automatic} wrongly automatic, "
            f"{entry.cost_per_100_pages_usd} USD per 100 pages"
        )


def cmd_workflow(args: argparse.Namespace) -> None:
    args.out.mkdir(parents=True, exist_ok=True)
    for workflow in build_workflows():
        path = args.out / f"{workflow['id']}.json"
        path.write_text(json.dumps(workflow, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"workflow written to {path}")


def cmd_quality(args: argparse.Namespace) -> None:
    clients = Clients(_settings(args.env_file))
    try:
        metrics = measure(_corpus(args.pack), clients)
    finally:
        clients.close()
    print(
        f"{metrics.route_accuracy} % routed correctly, {metrics.wrongly_approved} wrongly "
        f"approved, {metrics.needless_reviews} needless reviews"
    )
    if args.record_baseline:
        save_baseline(metrics, args.baseline)
        print(f"baseline written to {args.baseline}")
        return
    verify(metrics, load_baseline(args.baseline))


def cmd_deploy(args: argparse.Namespace) -> None:
    deploy(args.code, _settings(args.env_file))
    print("deployed")


def cmd_status(args: argparse.Namespace) -> None:
    write_status(args.result == "passed", args.commit)


def _add_stack_commands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    stacks = sub.add_parser("stacks", help="generate the labeled scanned stacks for measuring")
    stacks.add_argument("--out", type=Path, default=STACKS)
    stacks.add_argument("--files", type=Path, default=STACK_FILES)
    stacks.set_defaults(func=cmd_stacks)

    stack_bench = sub.add_parser("stack-benchmark", help="answer the stacks with Haiku and Sonnet")
    stack_bench.add_argument("--corpus", type=Path, default=STACKS)
    stack_bench.add_argument("--files", type=Path, default=STACK_FILES)
    stack_bench.add_argument("--results", type=Path, default=STACK_RESULTS)
    stack_bench.add_argument("--systems", default=",".join(STACK_SYSTEMS))
    stack_bench.add_argument("--budget", default="5.00", help="stop at this spend in USD")
    stack_bench.add_argument("--env-file", type=Path, default=Path(".env"))
    stack_bench.set_defaults(func=cmd_stack_benchmark)

    stack_report = sub.add_parser("stack-report", help="score stored stack answers")
    stack_report.add_argument("--corpus", type=Path, default=STACKS)
    stack_report.add_argument("--results", type=Path, default=STACK_RESULTS)
    stack_report.set_defaults(func=cmd_stack_report)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="belegerfassung",
        description="Invoice intake benchmark, quality check and deployment.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    corpus = sub.add_parser("corpus", help="generate the labeled corpus with PDF and scan files")
    corpus.add_argument("--size", type=int, default=100)
    corpus.add_argument("--seed", type=int, default=2027)
    corpus.add_argument("--out", type=Path, default=CORPUS)
    corpus.add_argument("--files", type=Path, default=FILES)
    corpus.set_defaults(func=cmd_corpus)

    pack = sub.add_parser("quality-pack", help="generate the fixed documents of the quality check")
    pack.add_argument("--out", type=Path, default=QUALITY_PACK)
    pack.set_defaults(func=cmd_quality_pack)

    bench = sub.add_parser("benchmark", help="answer the corpus with the selected systems")
    bench.add_argument("--corpus", type=Path, default=CORPUS)
    bench.add_argument("--files", type=Path, default=FILES)
    bench.add_argument("--results", type=Path, default=RESULTS)
    bench.add_argument("--systems", default="all", help="comma-separated keys or 'all'")
    bench.add_argument("--concurrency", type=int, default=4)
    bench.add_argument("--limit", type=int, default=0, help="only the first N documents")
    bench.add_argument(
        "--openrouter-reserve",
        default="1.00",
        help="stop when the OpenRouter key has less than this left in USD",
    )
    bench.add_argument(
        "--anthropic-budget", default="3.00", help="stop at this Anthropic spend in USD"
    )
    bench.add_argument("--env-file", type=Path, default=Path(".env"))
    bench.set_defaults(func=cmd_benchmark)

    report = sub.add_parser("report", help="score stored answers and write the tables")
    report.add_argument("--corpus", type=Path, default=CORPUS)
    report.add_argument("--results", type=Path, default=RESULTS)
    report.set_defaults(func=cmd_report)

    _add_stack_commands(sub)

    workflow = sub.add_parser("workflow", help="write the n8n workflows")
    workflow.add_argument("--out", type=Path, default=WORKFLOWS)
    workflow.set_defaults(func=cmd_workflow)

    quality = sub.add_parser("quality", help="run the live quality check against the baseline")
    quality.add_argument("--pack", type=Path, default=QUALITY_PACK)
    quality.add_argument("--baseline", type=Path, default=QUALITY_BASELINE)
    quality.add_argument(
        "--record-baseline", action="store_true", help="store this run as baseline"
    )
    quality.add_argument("--env-file", type=Path, default=Path(".env"))
    quality.set_defaults(func=cmd_quality)

    deploy_parser = sub.add_parser("deploy", help="update database, n8n and page on the server")
    deploy_parser.add_argument("--code", type=Path, default=Path.cwd())
    deploy_parser.add_argument("--env-file", type=Path, default=Path(".env"))
    deploy_parser.set_defaults(func=cmd_deploy)

    status = sub.add_parser("status", help="write the test status shown in the README")
    status.add_argument("result", choices=["passed", "failed"])
    status.add_argument("commit")
    status.set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        args.func(args)
    except BelegerfassungError as error:
        logger.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
