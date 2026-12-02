"""Command line entry point.

  sme-ocpp-sim [run] [-c CONFIG] [--host 127.0.0.1] [--http-port 8082] [--no-browser]
               [-v] [--log-format {text,json}] [--mini-csms] [--csms-host HOST] [--csms-port 9000]
               [--trace FILE]
  sme-ocpp-sim scenario run FILE [-c CONFIG] [--out verdict.json] [--junit junit.xml] [--trace frames.jsonl]
                            [--time-scale N] [-v] [--log-format {text,json}]
                            [--operator-exec "CMD ARGS"] [--operator-url URL] [--operator-timeout S]
  sme-ocpp-sim scenario run --suite cert/1.6 [--profile core] [--param cp=ID] [-c CONFIG] [--out ...] [--junit ...]
  sme-ocpp-sim scenario validate FILE|--suite S [-c CONFIG] [--param NAME=VALUE]
  sme-ocpp-sim scenario diagram FILE|--suite S [--format mermaid|json|html] [--out DIR_or_FILE]
  sme-ocpp-sim analyze TRACE [--json] [--charger ID] [--ocpp-version V]
  sme-ocpp-sim replay TRACE --csms URL [--charger ID] [--as ID] [--timing original|scale:N|asap]
                      [--password PW] [--out report.json] [--trace new.jsonl] [--fail-on-diff] [--json] ...
  sme-ocpp-sim --version

The common options and the web server start come from ``sme_sim_common.cli``. ``--mini-csms`` / ``--csms-host`` /
``--csms-port`` override ``mini_csms.enabled`` / ``host`` / ``port`` of the config for this run (saving the config
from the web UI then writes them, like any other running value).

``scenario run`` is headless (no web server): it starts the engine with the config, runs the scenario, writes the
verdict JSON (``--out``, default stdout) and exits 0 pass / 1 fail / 2 error, aborted or a load error (v0.3 M3) /
3 incomplete (no step failed, but an ``await_csms`` step got no CSMS command: no operator). ``--operator-exec`` /
``--operator-url`` / ``--operator-timeout`` override ``operator_hook.exec`` / ``url`` / ``timeout_s`` of the config
(:mod:`.scenario.hook`).

``analyze`` reads a trace (``ocppsim-trace/1``, or a header-less ``frames.jsonl`` = v0) and prints the summary of
:mod:`.trace.analyze` (``--json``: the ``ocppsim-analysis/1`` report); exit 0, 2 when the file cannot be read.
``replay`` re-sends the CALLs one charger of a trace sent to a CSMS and compares the answers
(:mod:`.trace.replay`, ``ocppsim-replay/1``); exit 0 done, 1 differences with ``--fail-on-diff``, 2 error (v0.3 M6).
``--trace FILE`` (web app) records every charger from the start (= config ``trace.path``, v0.3 M5).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Optional

from sme_sim_common.cli import add_common_args, run_web
from sme_sim_common.logs import setup_logging

from . import __version__

APP_NAME = "sme-ocpp-sim"
DEFAULT_HTTP_PORT = 8082  # series port table (sme-sim-common README)
DEFAULT_CSMS_PORT = 9000  # Mini CSMS WebSocket port (plan §11 Q3)
_PKG = Path(__file__).resolve().parent
# Bundled demo config: copied to ~/.sme-ocpp-sim/config.yaml on the first run without -c (default_config_path).
# Installed wheel: sme_ocpp_sim/configs; source tree, Docker image and Windows exe (PyInstaller puts the
# package under sys._MEIPASS, so __file__ resolves there): configs/ beside the package.
DEFAULT_CONFIG = next((p for p in (_PKG / "configs" / "demo-site.yaml", _PKG.parent / "configs" / "demo-site.yaml")
                       if p.exists()), _PKG.parent / "configs" / "demo-site.yaml")
USER_CONFIG_NAME = "config.yaml"

log = logging.getLogger(APP_NAME)


def default_config_path() -> Optional[Path]:
    """Config file used when started without ``-c``: the per-user ``~/.sme-ocpp-sim/config.yaml`` in every run
    mode (pip, source tree, Windows executable; Docker passes ``-c``). On the first run it is created as a copy of
    the bundled demo config (``sme_sim_common.config.default_config_path``), so Save from the web UI never writes
    into the package, the source tree or the temporary extraction directory of the exe (``sys._MEIPASS``, #27).
    An existing user file is never overwritten. ``None`` when there is neither a user file nor a bundled demo.
    The directory is shared with the user templates (``templates/``, :func:`.templates_builtin.user_data_dir`).
    When that file cannot be created (home directory not writable, or no home directory at all), prints why and
    exits with status 2.
    """
    from sme_sim_common.config import default_config_path as common_default

    try:
        target = Path.home() / f".{APP_NAME}" / USER_CONFIG_NAME
    except RuntimeError as e:  # no home directory (common#47)
        print(f"cannot locate the home directory: {e}; pass -c CONFIG", file=sys.stderr)
        raise SystemExit(2) from None
    created = not target.exists()
    try:
        user = common_default(APP_NAME, DEFAULT_CONFIG)
    except OSError as e:
        print(f"cannot create {target}: {e.strerror or e}; pass -c CONFIG", file=sys.stderr)
        raise SystemExit(2) from None
    except RuntimeError as e:  # no home directory (common#47)
        print(f"cannot locate the home directory: {e}; pass -c CONFIG", file=sys.stderr)
        raise SystemExit(2) from None
    if created and user.exists():
        log.info("created %s from the bundled %s", user, DEFAULT_CONFIG.name)
    return user if user.exists() else None


def config_error_text(e: BaseException, path: Optional[str]) -> str:
    """A config load error for the console: a located error (``ConfigError``) gets one ``<file>:<line>: ...`` line
    per error with its did-you-mean hint, as ``PUT /api/config`` reports them."""
    from sme_sim_common.config_errors import ConfigError

    if isinstance(e, ConfigError):
        return "\n" + e.text(path)
    return str(e)


def _load_config(path: Optional[str]):
    from .config import SimConfig, load_file

    if path is None:
        default = default_config_path()
        path = str(default) if default else None
    return (load_file(path) if path else SimConfig()), path


def _on_sigint(loop, abort):
    """Make Ctrl+C abort the scenario (the verdict is still written); returns the undo function. Windows has no
    ``loop.add_signal_handler``: a ``signal.signal`` handler hands the abort to the loop thread."""
    import signal

    try:
        loop.add_signal_handler(signal.SIGINT, abort)
        return lambda: loop.remove_signal_handler(signal.SIGINT)
    except (NotImplementedError, RuntimeError, ValueError):
        pass
    try:
        old = signal.signal(signal.SIGINT, lambda *_: loop.call_soon_threadsafe(abort))
    except ValueError:  # not the main thread
        return lambda: None
    return lambda: signal.signal(signal.SIGINT, old)


def _operator_hook(cfg, args):
    """The operator hook of this run: ``cfg.operator_hook`` with the ``--operator-*`` flags applied per field."""
    from .config import OperatorHookConfig
    from .scenario.hook import split_command
    from .scenario.model import ScenarioError

    base = cfg.operator_hook.model_dump() if cfg.operator_hook is not None else {}
    if args.operator_exec is not None:
        try:
            base["exec"] = split_command(args.operator_exec) or None
        except ValueError as e:
            raise ScenarioError(f"--operator-exec: {e}") from None
    if args.operator_url is not None:
        base["url"] = args.operator_url
    if args.operator_timeout is not None:
        base["timeout_s"] = args.operator_timeout
    if not base:
        return None
    try:
        return OperatorHookConfig.model_validate(base)
    except Exception as e:  # noqa: BLE001 - pydantic ValidationError
        raise ScenarioError(f"operator hook: {e}") from None


def scenario_main(argv) -> int:
    """``scenario run`` / ``scenario validate`` (exit codes: :mod:`.scenario.verdict`); ``scenario diagram``."""
    from .scenario import builtin

    if list(argv)[:1] == ["diagram"]:
        from .scenario import diagram
        return diagram.main(list(argv)[1:])

    ap = argparse.ArgumentParser(prog=f"{APP_NAME} scenario", description="Run or check a scenario file "
                                 "(format ocppsim-scenario/1) against a simulator config, without the web UI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "validate"):
        p = sub.add_parser(name, help="run the scenario headless" if name == "run" else "check the scenario only")
        p.add_argument("file", nargs="?", help="scenario YAML, or builtin:<name> for a built-in scenario "
                       f"({', '.join(e['name'] for e in builtin.listing()) or 'none'})")
        p.add_argument("-c", "--config", help="simulator config YAML (default: as the web app)")
        p.add_argument("--suite", help="instead of FILE: a pre-certification suite, e.g. cert/1.6 (its covered "
                       "cases one after another; partial cases ship but are not run: run their file on its own after "
                       "enabling the setting the index names; a pre-check, not a certification)")
        p.add_argument("--profile", action="append", default=[],
                       help="with --suite: only these profiles (repeat or comma-separate, e.g. core,reservation)")
        p.add_argument("--param", action="append", default=[], metavar="NAME=VALUE",
                       help="set a scenario parameter (repeatable; the value is text unless the scenario's default "
                       "is a number / bool, e.g. cp=CP001)")
        if name == "run":
            p.add_argument("--out", help="verdict JSON file (default: stdout)")
            p.add_argument("--junit", help="also write a JUnit XML report")
            p.add_argument("--trace", help="record the scenario's chargers into a trace file (ocppsim-trace/1)")
            p.add_argument("--time-scale", dest="time_scale", type=float,
                           help="sim speed for this run (overrides the config and the scenario's clock.time_scale)")
            p.add_argument("-v", "--verbose", action="store_true")
            p.add_argument("--log-format", dest="log_format", choices=("text", "json"), default="text")
            p.add_argument("--operator-exec", dest="operator_exec", metavar="CMD",
                           help="operator hook: a command run when an await_csms step starts (and before each suite "
                           "case), the event JSON on stdin; shell-like quoting, no shell (overrides operator_hook.exec)")
            p.add_argument("--operator-url", dest="operator_url", metavar="URL",
                           help="operator hook: POST the event JSON to this URL (overrides operator_hook.url)")
            p.add_argument("--operator-timeout", dest="operator_timeout", type=float, metavar="S",
                           help="operator hook timeout in seconds (overrides operator_hook.timeout_s, default 30)")
    args = ap.parse_args(argv)
    if args.cmd == "run":
        setup_logging(verbose=args.verbose, log_format=args.log_format)

    from .scenario import cert
    from .scenario import verdict as vd
    from .scenario.model import ScenarioError, expand, load_file as load_scenario, load_text

    if (args.file is None) == (args.suite is None):
        print("scenario error: give FILE or --suite", file=sys.stderr)
        return 2
    try:
        params = {}
        for item in args.param:
            k, sep, v = item.partition("=")
            if not sep or not k:
                raise ScenarioError(f"--param {item!r}: expected NAME=VALUE")
            params[k] = v  # text; cert.apply_params converts it when the scenario's default is not text
    except ScenarioError as e:
        print(f"scenario error: {e}", file=sys.stderr)
        return 2
    if args.suite is not None:
        return _suite_main(args, params)
    if args.profile:
        print("scenario error: --profile only with --suite", file=sys.stderr)
        return 2

    try:
        cfg, _path = _load_config(args.config)
        if args.file.startswith(builtin.PREFIX):
            sc = load_text(builtin.text(args.file))
        else:
            sc = load_scenario(args.file)
        if getattr(args, "time_scale", None) is not None:
            if args.time_scale <= 0:
                raise ScenarioError("--time-scale: must be > 0")
            sc = sc.model_copy(update={"clock": sc.clock.model_copy(update={"time_scale": args.time_scale})})
        cert.apply_params(sc, params)
        expand(sc, [c.id for c in cfg.chargers])
        hook = _operator_hook(cfg, args) if args.cmd == "run" else None
    except (ScenarioError, OSError) as e:
        print(f"scenario error: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - config errors
        print(f"config error: {config_error_text(e, args.config)}", file=sys.stderr)
        return 2
    if args.cmd == "validate":
        print(f"{args.file}: ok ({len(sc.tracks)} track(s))")
        return 0

    import asyncio

    from .engine import OcppEngine
    from .scenario.runner import ScenarioRunner

    async def run() -> dict:
        engine = OcppEngine(cfg)
        runner = engine.scenario = ScenarioRunner(engine, sc, source=args.file)
        runner.trace_path = args.trace
        runner.operator_hook = hook
        restore = _on_sigint(asyncio.get_running_loop(), runner.abort)
        try:
            await engine.start()
            runner.start()
            return await runner.wait()
        finally:
            restore()
            await engine.stop()

    try:
        verdict = asyncio.run(run())
        text = vd.to_json(verdict)
        if args.out:
            vd.write(args.out, text)
        else:
            sys.stdout.write(text)
        if args.junit:
            vd.write(args.junit, vd.to_junit(verdict))
    except KeyboardInterrupt:
        print("scenario aborted", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - engine start, run or writing the outputs
        print(f"scenario error: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    failed = _failing_steps(verdict)
    print(f"scenario {verdict['scenario']}: {verdict['result']} ({len(verdict['steps'])} step(s), "
          f"{verdict['wall_s']:.1f} s wall, {verdict['sim_s']:.0f} s sim)"
          + "".join(f"\n  {s['track']} {s['id']} {s['status']}: {s['message']}" for s in failed)
          + (f"\n  error: {verdict['error']}" if verdict.get("error") else ""), file=sys.stderr)
    return vd.exit_code(verdict["result"])


#: Step statuses the CLI lists after the result line (``aborted``: a step still running when the run was aborted).
FAILING_STEP_STATUSES = ("fail", "error", "aborted", "no_operator")


def _failing_steps(verdict) -> list:
    return [s for s in verdict["steps"] if s["status"] in FAILING_STEP_STATUSES]


def _suite_main(args, params) -> int:
    """``scenario run|validate --suite cert/<version>``: the covered cases of a pre-certification suite, each on a
    freshly started engine; one suite verdict (``--out``) and JUnit (``--junit``, one test case per test case ID)."""
    import asyncio

    from .scenario import cert
    from .scenario import verdict as vd
    from .scenario.model import ScenarioError, expand

    profiles = [p.strip() for item in args.profile for p in item.split(",") if p.strip()] or None
    try:
        cfg, _path = _load_config(args.config)
        ids = [c.id for c in cfg.chargers]
        chosen = cert.cases(args.suite, profiles)
        for case in chosen:
            if case.file is not None:
                sc = cert.scenario_of(case)
                cert.apply_params(sc, params, strict=False)
                expand(sc, ids)
        hook = _operator_hook(cfg, args) if args.cmd == "run" else None
    except (ScenarioError, OSError) as e:
        print(f"scenario error: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - config errors
        print(f"config error: {config_error_text(e, args.config)}", file=sys.stderr)
        return 2
    if not any(c.status == "covered" for c in chosen):
        print(f"scenario error: no covered case in selection ({args.suite}"
              + (f", profiles {','.join(profiles)}" if profiles else "") + ")", file=sys.stderr)
        return 2
    if args.cmd == "validate":
        n = {s: sum(c.status == s for c in chosen) for s in cert.STATUSES}
        print(f"{args.suite}: ok ({n['covered']} covered, {n['partial']} partial, {n['not_covered']} not covered)")
        return 0

    from .engine import OcppEngine
    from .scenario.runner import ScenarioRunner

    stop = {"now": False}
    suite = cert.PREFIX + cert.suite_name(args.suite)

    async def run_case(sc) -> dict:
        if args.time_scale is not None:
            sc = sc.model_copy(update={"clock": sc.clock.model_copy(update={"time_scale": args.time_scale})})
        if stop["now"]:
            return {"result": "aborted", "error": "suite aborted", "steps": []}
        if hook is not None:
            restore = _on_sigint(asyncio.get_running_loop(), lambda: stop.__setitem__("now", True))
            try:
                await cert.before_case(hook, suite, cfg, sc, stop)
            finally:
                restore()
            if stop["now"]:
                return {"result": "aborted", "error": "suite aborted", "steps": []}
        engine = OcppEngine(cfg)
        runner = engine.scenario = ScenarioRunner(engine, sc, source=f"{args.suite}/{sc.name}")
        runner.operator_hook, runner.suite = hook, suite

        def abort() -> None:
            stop["now"] = True
            runner.abort()

        restore = _on_sigint(asyncio.get_running_loop(), abort)
        try:
            await engine.start()
            runner.start()
            return await runner.wait()
        finally:
            restore()
            await engine.stop()

    def progress(case, entry) -> None:
        print(f"{case.id}: {entry['result']}" + (f" - {entry['message']}" if entry.get("message") else ""),
              file=sys.stderr)

    if args.time_scale is not None and args.time_scale <= 0:
        print("scenario error: --time-scale: must be > 0", file=sys.stderr)
        return 2
    try:
        verdict = asyncio.run(cert.run_suite(args.suite, run_case, profiles=profiles, params=params,
                                             on_case=progress))
        text = vd.to_json(verdict)
        if args.out:
            vd.write(args.out, text)
        else:
            sys.stdout.write(text)
        if args.junit:
            vd.write(args.junit, cert.suite_junit(verdict))
    except KeyboardInterrupt:
        print("scenario aborted", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - engine start, run or writing the outputs
        print(f"scenario error: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    c = {"incomplete": 0, **verdict["counts"]}   # the no-operator count is always shown
    print(f"suite {verdict['suite']}: {verdict['result']} (" + ", ".join(f"{v} {k}" for k, v in sorted(c.items()))
          + f", {verdict['wall_s']:.1f} s wall) - a pre-certification check, not a certification", file=sys.stderr)
    return vd.exit_code(verdict["result"])


def analyze_main(argv) -> int:
    """``analyze TRACE``: the trace summary (text, or ``--json``)."""
    import json

    from .trace.analyze import analyze, to_text
    from .trace.format import TraceError, load

    ap = argparse.ArgumentParser(prog=f"{APP_NAME} analyze", description="Summarise a trace file "
                                 "(ocppsim-trace/1, or a frames.jsonl export = v0): per action CALL / result / "
                                 "error counts and latency, connection, transactions, protocol anomalies, "
                                 "Smart Charging profile timeline")
    ap.add_argument("file", help="trace file (rotated parts named by its footer are read too)")
    ap.add_argument("--json", action="store_true", help="print the ocppsim-analysis/1 JSON report")
    ap.add_argument("--charger", help="only this charger id")
    ap.add_argument("--ocpp-version", dest="ocpp_version", choices=("1.6", "2.0.1", "2.1"),
                    help="OCPP version of chargers the trace does not name (v0 files); default: detected "
                         "from the actions")
    args = ap.parse_args(argv)
    try:
        trace = load(args.file)
    except (OSError, TraceError, UnicodeDecodeError) as e:
        print(f"analyze: cannot read {args.file}: {e}", file=sys.stderr)
        return 2
    if args.ocpp_version:
        known = {c["id"] for c in (trace.header or {}).get("chargers", []) if isinstance(c, dict)}
        extra = [{"id": cid, "ocpp_version": args.ocpp_version} for cid in
                 sorted({str(f.get("charger")) for f in trace.frames} - known)]
        trace.header = {**(trace.header or {}), "chargers": [*(trace.header or {}).get("chargers", []), *extra]}
    report = analyze(trace, charger=args.charger)
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(to_text(report))
    return 0


def replay_main(argv) -> int:
    """``replay TRACE --csms URL``: charger-side replay of a trace against a CSMS (v0.3 M6)."""
    import asyncio
    import json

    from .trace.format import TraceError, load
    from .trace.replay import UNKNOWN_CALL_MODES, VERSIONS, Replayer, ReplayError, exit_code, to_text

    ap = argparse.ArgumentParser(prog=f"{APP_NAME} replay", description="Re-send the CALLs one charger of a trace "
                                 "sent to a CSMS (new uniqueIds, timestamps shifted to now, transactionIds "
                                 "re-mapped), answer the CSMS CALLs with the recorded answers and report the "
                                 "differences of the CSMS answers (ocppsim-replay/1)")
    ap.add_argument("file", help="trace file (ocppsim-trace/1 or a frames.jsonl export = v0)")
    ap.add_argument("--csms", required=True, help="CSMS WebSocket URL without the charger id, e.g. ws://host:9000/ocpp")
    ap.add_argument("--charger", help="the charger of the trace to replay (needed when the trace has several)")
    ap.add_argument("--as", dest="as_id", help="connect with this charger identity instead of the recorded one")
    ap.add_argument("--timing", default="original",
                    help="original (recorded gaps, default), scale:N (gaps / N) or asap (next CALL right after "
                         "the answer)")
    ap.add_argument("--max-gap", dest="max_gap", type=float, metavar="SECONDS",
                    help="cap each wait between two CALLs (original / scale:N; default: no cap)")
    ap.add_argument("--session", type=int, metavar="N",
                    help="replay only the N-th connection (1-based) of the charger (default: all, merged)")
    ap.add_argument("--password", help="Basic Auth password (Security Profile 1 / 2; the trace is masked)")
    ap.add_argument("--ca-file", dest="ca_file", help="CA bundle (PEM) for wss://")
    ap.add_argument("--insecure", action="store_true", help="wss:// without certificate checks (testing only)")
    ap.add_argument("--client-cert", dest="client_cert", help="TLS client certificate chain (PEM; profile 3)")
    ap.add_argument("--client-key", dest="client_key", help="TLS client private key (PEM; profile 3)")
    ap.add_argument("--ocpp-version", dest="ocpp_version", choices=VERSIONS,
                    help="OCPP version when the trace does not name it (v0 files: pass it, the guess is noted in the report)")
    ap.add_argument("--unknown-call", dest="unknown_call", choices=UNKNOWN_CALL_MODES, default="reject",
                    help="a CSMS CALL the trace has no answer for: reject = CALLERROR NotImplemented (default), "
                         "noreply = no answer")
    ap.add_argument("--no-tx-suffix", dest="tx_suffix", action="store_false",
                    help="2.0.1 / 2.1: keep the recorded transactionIds (default: add a run suffix)")
    ap.add_argument("--call-timeout", dest="call_timeout", type=float, default=30.0,
                    help="seconds to wait for each CSMS answer (default 30)")
    ap.add_argument("--out", help="write the ocppsim-replay/1 JSON report to this file")
    ap.add_argument("--trace", help="record this replay into a new trace file (ocppsim-trace/1)")
    ap.add_argument("--json", action="store_true", help="print the JSON report instead of the text summary")
    ap.add_argument("--fail-on-diff", dest="fail_on_diff", action="store_true",
                    help="exit 1 when an answer differs from the recorded one")
    ap.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = ap.parse_args(argv)
    # stdout carries the report: logs go to stderr, warnings only unless -v
    setup_logging(verbose=args.verbose, level=None if args.verbose else logging.WARNING, stream=sys.stderr)
    try:
        trace = load(args.file)
        replayer = Replayer(trace, csms_url=args.csms, charger=args.charger, as_id=args.as_id, timing=args.timing,
                            session=args.session, max_gap=args.max_gap, password=args.password, ocpp_version=args.ocpp_version,
                            unknown_call=args.unknown_call, tx_suffix=args.tx_suffix,
                            call_timeout=args.call_timeout, ca_file=args.ca_file, verify_tls=not args.insecure,
                            client_cert_file=args.client_cert, client_key_file=args.client_key,
                            out_trace=args.trace, trace_name=args.file)
    except (OSError, TraceError, ReplayError, UnicodeDecodeError) as e:
        print(f"replay: {e}", file=sys.stderr)
        return 2
    report = asyncio.run(replayer.run())
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    sys.stdout.write(text if args.json else to_text(report))
    return exit_code(report, fail_on_diff=args.fail_on_diff)


def main(argv=None) -> int:
    rest = sys.argv[1:] if argv is None else list(argv)
    if rest[:1] == ["scenario"]:
        return scenario_main(rest[1:])
    if rest[:1] == ["analyze"]:
        return analyze_main(rest[1:])
    if rest[:1] == ["replay"]:
        return replay_main(rest[1:])
    if rest[:1] == ["run"]:
        rest = rest[1:]
    ap = argparse.ArgumentParser(prog=APP_NAME,
                                 description="OCPP charging station simulator with a web UI; "
                                             "default config (no -c): ~/.sme-ocpp-sim/config.yaml, created on the "
                                             "first run as a copy of the bundled demo-site.yaml")
    add_common_args(ap, default_http_port=DEFAULT_HTTP_PORT, app_name=APP_NAME, version=__version__,
                    templates=False, log_format=True)
    g = ap.add_argument_group("Mini CSMS (built-in simple CSMS, overrides the mini_csms block)")
    g.add_argument("--mini-csms", dest="mini_csms", action="store_true", default=None,
                   help="enable the Mini CSMS WebSocket server")
    g.add_argument("--csms-host", dest="csms_host", help="Mini CSMS listen host (use 0.0.0.0 in Docker)")
    g.add_argument("--csms-port", dest="csms_port", type=int,
                   help=f"Mini CSMS listen port (default {DEFAULT_CSMS_PORT})")
    ap.add_argument("--trace", help="record every charger into this trace file from the start (ocppsim-trace/1; "
                    "overrides trace.path)")
    args = ap.parse_args(rest)

    setup_logging(verbose=args.verbose, log_format=args.log_format)  # --log-format json: one object per line

    from .config import SimConfig, load_file
    from .engine import OcppEngine

    path = args.config
    try:
        if path is None:
            default = default_config_path()
            path = str(default) if default else None
        log.info("config file: %s", path or "(none, built-in defaults)")
        cfg = load_file(path) if path else SimConfig()
        override = {k: v for k, v in (("enabled", args.mini_csms), ("host", args.csms_host),
                                      ("port", args.csms_port)) if v is not None}
        if override:
            # only the set fields: config_text is merged from them, defaults must not be spelled out
            cfg = SimConfig.model_validate({**cfg.model_dump(exclude_unset=True),
                                            "mini_csms": {**cfg.mini_csms.model_dump(exclude_unset=True), **override}})
        text = Path(path).read_text(encoding="utf-8") if path else None
        engine = OcppEngine(cfg, config_text=text, config_path=path)
        if override:  # not unsaved edits: the dirty test applies them to the saved file too
            engine.cli_overrides = {"mini_csms": override}
        if args.trace:   # not cfg.trace.path: the config is written back to its file
            engine.trace_start_path = args.trace
        if path:
            engine.log_event("config", f"config file: {path}")  # also in the web UI event log
    except Exception as e:  # noqa: BLE001
        print(f"config error: {config_error_text(e, path)}", file=sys.stderr)
        return 2

    from .web import create_app

    run_web(create_app(engine, path, host=args.host), args, name=f"SME OCPPSim v{__version__}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
