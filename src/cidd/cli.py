import argparse
import json
import math
from pathlib import Path
import time
import sys
import subprocess
import yaml
from cidd.engine import project as project_manager

from cidd.engine.templates import create_project
from cidd.contracts.materializer import build_graph, write_graph
from cidd.contracts.expander import expand_repository_contracts, REPOSITORY_RESPONSE_SCHEMA
from cidd.providers.factory import create_provider
from cidd.providers.base import LLMProviderError
from cidd.engine.generation import generate_graph, GenerationError, load_verified_graph
from cidd.genome.parser import GenomeError, load_genome
from cidd.genome.validator import validate_genome
from cidd.engine.assembly import assemble, AssemblyError
from cidd.engine.managed import managed_assemble
from cidd.workers.response_schema import WORKER_RESPONSE_SCHEMA
from cidd.engine.selective import selective_generate, verified_snapshot, plan
from cidd.engine.retry_policy import RetryPolicy, AttemptSettings

def positive_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Expected a positive number of seconds") from error
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("Expected a positive finite number of seconds")
    return seconds


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="cidd",
        description="Contract Isolated Driven Development",
    )

    parser.add_argument(
        "--version",
        action="version",
        version="CIDD 0.1.0",
    )

    commands = parser.add_subparsers(dest="command")

    init = commands.add_parser("init", help="Initialize an empty project directory")
    init.add_argument("framework", choices=["flutter"])
    init.add_argument("--model", default=project_manager.DEFAULTS["model"])
    config = commands.add_parser("config", help="Show or change project settings")
    config.add_argument("--set", nargs=2, action="append", metavar=("KEY", "VALUE"))
    reset = commands.add_parser("reset", help="Remove managed artifacts only")
    reset.add_argument("--yes", action="store_true", help="Confirm removal")

    new_project = commands.add_parser(
        "new-project",
        help="Create a project from a template",
    )

    new_project.add_argument("name")
    new_project.add_argument(
        "--from-template",
        dest="template",
        required=True,
    )

    commands.add_parser(
        "validate",
        help="Validate the project genome",
    )



    graph_command = commands.add_parser(
        "build-graph", help="Build and seal the contract graph from the genome"
    )
    graph_command.add_argument("--genome", type=Path, default=Path("genome/genome.yaml"))
    graph_command.add_argument("--output", type=Path, default=Path(".cidd/contract-graph.json"))


    graph_command.add_argument(
        "--provider",
        choices=["ollama", "meta"],
        default="ollama",
    )
    graph_command.add_argument("--model", default=None)


    generate_command = commands.add_parser("generate", help="Generate staged sources from a sealed graph")
    generate_command.add_argument("--graph", type=Path, default=Path(".cidd/contract-graph.json"))
    generate_command.add_argument("--output", type=Path, default=Path(".cidd/generated-runs"))


    generate_command.add_argument(
        "--provider",
        choices=["ollama", "meta"],
        default="ollama",
    )
    generate_command.add_argument("--model", default=None)
    generate_command.add_argument("--timeout", type=positive_seconds, default=None,
                                  help="Provider socket timeout in seconds (Ollama default: 900)")
    generate_command.add_argument("--warmup", action=argparse.BooleanOptionalAction, default=False,
                                  help="Preload the Ollama model before generation")
    generate_command.add_argument("--warmup-timeout", type=positive_seconds, default=None,
                                  help="Ollama preload socket timeout (default: 900 seconds)")

    generate_command.add_argument(
        "--structured",
        action=argparse.BooleanOptionalAction, default=False,
        help="Use the structured worker response protocol v0.2",
    )

    generate_command.add_argument(
        "--auto-retry", action=argparse.BooleanOptionalAction, default=False,
        help="Retry rejected contracts once with isolated feedback and reasoning (Ollama structured generation)",
    )

    generate_command.add_argument(
        "--package-name",
        type=str,
        default=None,
        help="Explicit Dart package name for staged generation",
    )

    generate_command.add_argument(
        "--force",
        action="store_true",
        help="Regenerate all contracts without reusing previous implementations",
    )

    generate_command.add_argument(
        "--snapshot",
        type=Path,
        default=None,
        help="Use a previously validated snapshot as the generation baseline",
    )

    generate_command.add_argument(
        "--reuse-run",
        type=Path,
        default=None,
        help="Reuse implementations from a previous generation run",
    )

    generate_command.add_argument(
        "--regenerate",
        nargs="+",
        metavar="CONTRACT_ID",
        default=None,
        help="Force regeneration of selected contracts",
    )


    assemble_command = commands.add_parser(
        "assemble",
        help="Assemble generated contracts into a Flutter project",
    )

    assemble_command.add_argument(
        "--graph",
        type=Path,
        default=Path(".cidd/contract-graph.json"),
    )

    assemble_command.add_argument(
        "--run",
        type=Path,
        default=None,
        help="Generation run directory",
    )

    assemble_command.add_argument(
        "--project",
        type=Path,
        default=Path("."),
    )

    assemble_command.add_argument(
        "--output",
        type=Path,
        default=None,
    )

    assemble_command.add_argument(
        "--no-analyze",
        action="store_true",
        help="Skip Flutter dependency preparation and static analysis",
    )


    assemble_command.add_argument("--staging-only", action="store_true")
    assemble_command.add_argument("--adopt-main-sha256", default=None)
    args = parser.parse_args()
    managed_mode = False
    try:
        root = project_manager.discover(Path.cwd()) if args.command != "init" else None
        if args.command == "init":
            project_manager.init_flutter(Path.cwd(), {**project_manager.DEFAULTS, "model": args.model})
            print("[OK] Project initialized. Edit genome/genome.yaml before building the graph.")
            return
        if args.command in ("config", "reset"):
            if root is None:
                raise ValueError("No initialized CIDD project found")
            if args.command == "config":
                settings = project_manager.read_config(root)
                for key, value in args.set or []:
                    if key not in settings:
                        raise ValueError(f"Unknown setting: {key}")
                    settings[key] = value if key in ("provider", "model") else yaml.safe_load(value)
                if args.set:
                    project_manager.write_config(root, settings)
                print(yaml.safe_dump(settings, sort_keys=False), end="")
            else:
                for path in project_manager.reset(root, args.yes):
                    print(f"{'Removed if present' if args.yes else 'Would remove'}: {path}")
                if not args.yes:
                    print("Use cidd reset --yes to confirm.")
            return
        if root is not None and args.command in ("validate", "build-graph", "generate", "assemble"):
            settings = project_manager.read_config(root)
            explicit = {arg.split('=', 1)[0] for arg in sys.argv[1:] if arg.startswith('--')}
            if args.command in ("build-graph", "generate"):
                for key in ("provider", "model"):
                    if '--' + key not in explicit:
                        setattr(args, key, settings[key])
            if args.command == "build-graph":
                if '--genome' not in explicit:
                    args.genome = root / 'genome/genome.yaml'
                if '--output' not in explicit:
                    args.output = root / '.cidd/contract-graph.json'
            if args.command == "generate":
                for key in ('timeout', 'warmup', 'warmup_timeout', 'structured', 'auto_retry'):
                    flag = '--' + key.replace('_', '-')
                    if flag not in explicit and '--no-' + flag[2:] not in explicit:
                        setattr(args, key, settings[key])
                if not args.warmup and '--warmup-timeout' not in explicit:
                    args.warmup_timeout = None
                if '--graph' not in explicit:
                    args.graph = root / '.cidd/contract-graph.json'
                if '--output' not in explicit:
                    args.output = root / '.cidd/generated-runs'
                if '--package-name' not in explicit and '--graph' not in explicit and args.snapshot is None:
                    from cidd.engine.dart_package import resolve_package_name
                    args.package_name = resolve_package_name(args.graph)
                    if args.package_name is None:
                        raise ValueError("Missing project pubspec.yaml")
                # Only implicitly reuse managed runs for the default graph/output.
                if not (args.force or args.snapshot or args.reuse_run or {'--graph', '--output', '--provider', '--model', '--package-name'} & explicit):
                    previous = project_manager.latest_run(root)
                    if previous is not None:
                        old = json.loads((previous / 'manifest.json').read_text(encoding='utf-8'))
                        if (old.get('model') == args.model and old.get('provider') == args.provider
                                and old.get('package_name') == args.package_name
                                and old.get('generation_configuration', {}).get('structured') == args.structured
                                and old.get('generation_configuration', {}).get('auto_retry') == args.auto_retry):
                            args.reuse_run = previous
            if args.command == "assemble":
                if '--graph' not in explicit:
                    args.graph = root / '.cidd/contract-graph.json'
                if '--project' not in explicit:
                    args.project = root
                if args.run is None:
                    args.run = project_manager.latest_run(root)
                managed_mode = args.output is None and '--project' not in explicit
        if args.command == "assemble" and args.run is None:
            parser.error("--run is required when no managed generation run exists")
    except (OSError, ValueError, yaml.YAMLError, subprocess.CalledProcessError) as error:
        parser.error(str(error))

    if args.command == "new-project":
        package_root = Path(__file__).resolve().parent
        packaged_templates = package_root / "templates"
        repository_templates = package_root.parents[1] / "templates"

        templates_dir = (
            packaged_templates
            if (packaged_templates / args.template).is_dir()
            else repository_templates
        )

        try:
            project = create_project(
                name=args.name,
                template=args.template,
                templates_dir=templates_dir,
                destination_dir=Path.cwd(),
            )
        except (ValueError, FileNotFoundError, FileExistsError) as error:
            parser.error(str(error))

        print(f"Project created: {project}")
    elif args.command == "validate":
        try:
            genome_path = (
                (root or Path.cwd()) / "genome" / "genome.yaml"
            )

            genome = load_genome(genome_path)
            validate_genome(genome)

        except GenomeError as error:
            print(f"[FAIL] {error}")
            raise SystemExit(1) from error

        print("CIDD 0.1.0 - Genome Validation")
        print("[PASS] Genome syntax and structure")
        print("Genome valid.")

    elif args.command == "build-graph":
        try:
            genome = load_genome(args.genome)
            validate_genome(genome)


            # Repository expansion has a different response protocol from workers.
            options = {"response_schema": REPOSITORY_RESPONSE_SCHEMA} if args.provider == "ollama" else {}
            provider = create_provider(
                provider=args.provider,
                model=args.model,
                **options,
            )

            expanded, usage = expand_repository_contracts(
                genome,
                provider,
            )

            graph = build_graph(expanded)
            write_graph(graph, args.output)
            for result in usage:
                print(f"[LLM] Expansion input={result.input_tokens} output={result.output_tokens}")
        except (GenomeError, OSError, LLMProviderError) as error:
            print(f"[FAIL] {error}")
            raise SystemExit(1) from error
        print(f"[PASS] Sealed graph: {len(graph.contracts)} contracts")
        print(f"Fingerprint: {graph.fingerprint}")
        print(f"Written: {args.output}")
    elif args.command == "generate":
        start_time = time.perf_counter()
        try:
            if args.force and args.reuse_run is not None:
                parser.error(
                    "--force and --reuse-run cannot be combined"
                )

            if args.snapshot is not None and args.reuse_run is not None:
                parser.error(
                    "--snapshot and --reuse-run cannot be combined"
                )

            if args.regenerate and args.reuse_run is None:
                parser.error(
                    "--regenerate requires --reuse-run"
                )

            if args.force and args.snapshot is not None:
                parser.error("--force and --snapshot cannot be combined")

            from cidd.engine.snapshot_selector import select_active_snapshot

            project_root = args.graph.resolve().parent.parent

            snapshot = None
            if not args.force and args.reuse_run is None:
                snapshot = (
                    args.snapshot
                    or select_active_snapshot(project_root)
                )

            if args.structured:
                if args.provider != "ollama":
                    parser.error(
                        "Structured generation currently requires Ollama"
                    )

                if snapshot is not None:
                    parser.error(
                        "Structured generation currently requires --force "
                        "when an active snapshot exists"
                    )

            if args.auto_retry:
                if args.provider != "ollama" or not args.structured:
                    parser.error("--auto-retry requires Ollama and --structured")
                if snapshot is not None:
                    parser.error("--auto-retry does not support snapshots; use --force or --reuse-run")

            if args.provider != "ollama" and (args.warmup or args.warmup_timeout is not None):
                parser.error("Model warm-up requires Ollama")
            if args.warmup_timeout is not None and not args.warmup:
                parser.error("--warmup-timeout requires --warmup")

            provider_options = {}
            if args.timeout is not None:
                provider_options["timeout"] = args.timeout
            if args.warmup:
                provider_options["keep_alive"] = "30m"
                if args.warmup_timeout is not None:
                    provider_options["warmup_timeout"] = args.warmup_timeout

            if args.structured:
                provider_options["response_schema"] = WORKER_RESPONSE_SCHEMA

            provider = create_provider(
                provider=args.provider,
                model=args.model,
                **provider_options,
            )

            retry_options = {}
            if args.auto_retry:
                def attempt_provider(settings: AttemptSettings):
                    return create_provider(
                        provider=args.provider, model=args.model,
                        think=settings.think, **provider_options,
                    )

                retry_options = {
                    "retry_policy": RetryPolicy(),
                    "attempt_provider": attempt_provider,
                }

            if args.package_name is not None and snapshot is not None:
                raise ValueError(
                    "--package-name is not supported with snapshots yet"
                )

            warmup_seconds = None
            if args.warmup:
                # Validate graph and reuse provenance before allocating model resources.
                if not load_verified_graph(args.graph):
                    raise GenerationError("No contracts to generate")
                if args.reuse_run is not None:
                    old = verified_snapshot(args.reuse_run)
                    current = json.loads(args.graph.read_text(encoding="utf-8"))
                    previous = json.loads((args.reuse_run / "manifest.json").read_text(encoding="utf-8"))
                    plan(current, old, previous, force_contracts=set(args.regenerate or ()))
                if snapshot is not None and not snapshot.is_dir():
                    raise GenerationError(f"Missing snapshot: {snapshot}")
                print(f"Provider: {args.provider}", flush=True)
                print(f"Model: {provider.model}", flush=True)
                print(f"Context: {provider.num_ctx:,} tokens", flush=True)
                print(f"Generation timeout: {provider.timeout:g}s", flush=True)
                print("[INIT] Loading model into memory...", flush=True)
                warmup_seconds = provider.warmup()
                print(f"[READY] Model ready in {warmup_seconds:.2f}s", flush=True)

            if args.reuse_run is not None:
                report = selective_generate(
                    args.graph,
                    args.reuse_run,
                    args.output,
                    provider,
                    structured=args.structured,
                    force_contracts=set(args.regenerate or ()),
                    package_name=args.package_name,
                    **retry_options,
                )

            elif snapshot is None:
                report = generate_graph(
                    args.graph,
                    args.output,
                    provider,
                    structured=args.structured,
                    package_name=args.package_name,
                    **retry_options,
                )
            else:
                from cidd.engine.snapshot_selective import generate_from_snapshot

                report = generate_from_snapshot(
                    args.graph,
                    snapshot,
                    args.output,
                    provider,
                )

            mode = (
                "FORCED" if args.force
                else "SELECTIVE_FORCED" if args.regenerate
                else "SELECTIVE" if args.reuse_run is not None
                else "INCREMENTAL" if snapshot is not None
                else "FULL"
            )
            report["generation_mode"] = mode

            manifest_path = Path(report["run_dir"]) / "manifest.json"

            manifest = json.loads(
                manifest_path.read_text(encoding="utf-8")
            )

            manifest["generation_mode"] = mode
            # Settings for this invocation, not provenance of reused source files.
            manifest["provider"] = args.provider
            model = getattr(provider, "model", None)
            manifest["model"] = model if isinstance(model, str) else args.model
            manifest["generation_configuration"] = {
                "structured": args.structured,
                "auto_retry": args.auto_retry,
                "warmup": args.warmup,
                **{key: getattr(provider, key) for key in (
                    "timeout", "warmup_timeout", "keep_alive", "temperature", "seed",
                    "top_k", "num_ctx", "think", "reasoning_effort", "max_output_tokens"
                ) if isinstance(getattr(provider, key, None), (str, int, float, bool))},
            }
            if args.warmup:
                manifest["model_warmup_seconds"] = warmup_seconds

            manifest_path.write_text(
                json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            print(f"Generation mode: {mode}")

        except (GenerationError, LLMProviderError, OSError, ValueError) as error:
            print(f"[FAIL] {error}")
            raise SystemExit(1) from error

        print(f"Tokens: input={report['input_tokens']} output={report['output_tokens']}")

        if args.auto_retry and "attempt_metrics" in manifest:
            metrics = manifest["attempt_metrics"]
            print(f"Attempts: {metrics['attempt_count']} | "
                  f"First-pass successes: {metrics['first_attempt_successes']} | "
                  f"Recovered: {metrics['recovered_contracts']}/{metrics['retried_contracts']}")

        elapsed_seconds = time.perf_counter() - start_time
        print(f"Time elapsed: {elapsed_seconds:.0f} s")

        print(f"Staging: {report['run_dir']}")

        if any(
            item["status"] not in ("GENERATED", "REUSED")
            for item in report["results"]
        ):
            raise SystemExit(1)

    elif args.command == "assemble":
        output = args.output or (
            args.project / ".cidd" / "assembled" / args.run.name
        )

        try:
            if managed_mode:
                output, report, publication = managed_assemble(
                    graph_path=args.graph, run_dir=args.run, project=args.project,
                    adopt_main_sha256=args.adopt_main_sha256,
                    staging_only=args.staging_only, analyze=not args.no_analyze,
                )
                if publication is not None:
                    print(f"Deployment: {publication['files_deployed']} files published")
            else:
                if args.adopt_main_sha256 is not None:
                    raise ValueError("--adopt-main-sha256 requires managed assembly")
                report = assemble(
                    graph_path=args.graph, run_dir=args.run, project=args.project,
                    output=output, analyze=not args.no_analyze,
                )
        except (AssemblyError, OSError, ValueError) as error:
            print(f"[FAIL] Assembly: {error}")
            raise SystemExit(1) from error

        print(f"Assembly: {output}")

        for item in report["contracts"]:
            print(
                f"[{item['status']}] {item['id']}"
                + (
                    f" - {item['diagnostic']}"
                    if item.get("diagnostic")
                    else ""
                )
            )

        print(f"Bootstrap: {report['bootstrap']['status']}")
        print(f"Pub get: {report['pub_get']['status']}")
        print(f"Analyzer: {report['analyzer']['status']}")
        print(f"Report: {output / 'cidd-assembly-report.json'}")

        contracts_ok = all(
            item["status"] == "ASSEMBLED"
            for item in report["contracts"]
        )

        bootstrap_ok = report["bootstrap"]["status"] == "PASS"

        if args.no_analyze:
            validation_ok = True
        else:
            validation_ok = (
                report["pub_get"]["status"] == "PASS"
                and report["analyzer"]["status"] == "PASS"
            )

        if not (contracts_ok and bootstrap_ok and validation_ok):
            raise SystemExit(1)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
