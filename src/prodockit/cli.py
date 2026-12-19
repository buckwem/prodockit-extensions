# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""The `prodockit` command-line tool - no Python required. Add `prodockit`
(this package) to your project, then run its commands from wherever your
`zensical.toml` lives:

```bash
prodockit pdf         # build a PDF from your site
prodockit sync-repo   # match repo links/icon/badges to your git remote
```

Both read what they need from that same config file, the way
`zensical build`/`zensical serve` do. See `prodockit.pdf.config` and
`prodockit.sync_repo` for exactly what each one reads.

This module is the CLI for the whole package, not just the PDF build -
`prodockit.pdf.cli` re-exports `main` from here so that the older
`prodockit.pdf.cli:main` entry point keeps working.
"""

from __future__ import annotations

import difflib
import pathlib
import shlex
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, ParamSpec, TypeVar

import click

import prodockit

if TYPE_CHECKING:
    from prodockit.portable.project import Prepared
from prodockit import __version__
from prodockit.adopt import (
    MANIFEST as ADOPT_MANIFEST,
)
from prodockit.adopt import (
    AdoptError,
    AdoptOptions,
    Step,
    component_asset_exclusions,
)
from prodockit.adopt import apply as apply_adoption
from prodockit.adopt import (
    apply_step as apply_adopt_step,
)
from prodockit.adopt import (
    assess as assess_adoption,
)
from prodockit.adopt import build_command as adopt_build_command
from prodockit.adopt import resolve_options as resolve_adopt_options
from prodockit.adopt import (
    write_manifest as write_adopt_manifest,
)
from prodockit.adopt_settings import SettingsError as AdoptSettingsError
from prodockit.adopt_settings import load_snapshot as load_adopt_settings_snapshot
from prodockit.bootstrap import (
    PROMPTS,
    STAGES,
    BootstrapConfig,
    BootstrapConfigError,
    Context,
    Plan,
    Stage,
    StageReport,
    Status,
    UnsupportedHostError,
    apply_stage,
    authenticate_sudo,
    bootstrap_local_config_path,
    check_all,
    connection_problem,
    default_for,
    forget_contacts,
    host_problem,
    missing_keys,
    needs_sudo,
    own_project_exists,
    own_project_has_content,
    plan_all,
    project_on_host,
    question_for,
    resolve_host,
    site_url,
    surrey,
)
from prodockit.bootstrap import build_context as build_bootstrap_context
from prodockit.bootstrap import load as load_bootstrap_config
from prodockit.bootstrap import save as save_bootstrap_config
from prodockit.bootstrap.config import keep_out_of_git
from prodockit.bootstrap.model import WINDOWS
from prodockit.bootstrap.recovery import (
    BootstrapRunJournal,
    bootstrap_report_path,
    recovery_advice,
)
from prodockit.environment import BuildEnvironmentError, check_pdf_environment
from prodockit.pdf.build import PdfBuildError
from prodockit.pdf.config import (
    build_pdf_from_built_site,
    build_source_bundle_from_zensical_config,
)
from prodockit.pdf.mermaid import MermaidBackendUnavailableError, MermaidRenderError
from prodockit.pdf.project_files import PdfProjectFilesError, prepare_project_files
from prodockit.pdf.python_requirements import (
    PdfPythonRequirementsError,
    prepare_pdf_python_requirements,
)
from prodockit.pdf.runtime_config import COMPONENTS, PdfRuntimeConfigError
from prodockit.pdf.runtime_prepare import (
    RuntimeProviderUnavailableError,
    current_runtime_environment,
    prepare_runtime_components,
    standalone_weasyprint_available,
)
from prodockit.pdf.runtime_store import RuntimeStoreError
from prodockit.pdf.site import BuiltSiteError, reject_portable_site
from prodockit.pdf.source_bundle import SourceBundleError
from prodockit.portable.cli import configured_portable, register_commands
from prodockit.project_config import ProjectConfigError, load_project_config
from prodockit.renderer_resilience import RetryNotice
from prodockit.revision_dates import RevisionDateError, update_built_site_revision_dates
from prodockit.settings import SettingError, resolve_index_settings
from prodockit.sync_repo import SyncRepoError, sync_repo_metadata

_P = ParamSpec("_P")
_R = TypeVar("_R")

# Okabe-Ito orange: colour-vision-deficiency safe and clearer than yellow on
# the dark backgrounds commonly used by terminal applications.
_WARNING_COLOUR = (230, 159, 0)


# These are presentation groups, not execution units: stages still run in
# their established dependency order and are rechecked immediately before
# use.
_BOOTSTRAP_PHASES: tuple[tuple[str, frozenset[str]], ...] = (
    ("Preflight", frozenset({"own-venv"})),
    ("Core tools", frozenset({"vscode", "git"})),
    (
        "Git and host",
        frozenset({"ssh-key", "ssh-config", "ssh-agent", "ssh-upload"}),
    ),
    (
        "Project",
        frozenset(
            {
                "clone-source",
                "clone",
                "fresh-history",
                "own-project",
                "pages",
                "remote",
                "identity",
            }
        ),
    ),
    (
        "Build toolchain",
        frozenset({"project-env"}),
    ),
    (
        "Editor and project",
        frozenset({"extensions", "vscode-settings", "csl-style"}),
    ),
    ("Publish", frozenset({"first-push", "site"})),
)

_BOOTSTRAP_INSTALL_STAGES = frozenset(
    {
        "own-venv",
        "vscode",
        "git",
        "ssh-key",
        "clone",
        "project-env",
        "extensions",
        "csl-style",
    }
)
_BOOTSTRAP_CONFIGURE_STAGES = frozenset(
    {"ssh-config", "ssh-agent", "remote", "identity", "vscode-settings"}
)


def _bootstrap_phase(stage_id: str) -> tuple[int, str] | None:
    """Return the display phase for a real bootstrap stage."""
    for number, (name, stage_ids) in enumerate(_BOOTSTRAP_PHASES, start=1):
        if stage_id in stage_ids:
            return number, name
    return None


def _bootstrap_action(report: StageReport, plan: Plan | None = None) -> str:
    """Describe work in terms a reader can use to judge its risk."""
    plan = plan or report.plan
    if plan is None:
        return "WAIT" if report.result.status is Status.BLOCKED else "CHECK"
    if plan.action:
        return plan.action.upper()
    if plan.choices:
        return "CHOOSE"
    if report.stage.id == "fresh-history":
        return "ARCHIVE"
    if report.stage.id == "ssh-upload":
        return "MANUAL"
    if report.stage.id == "git" and report.result.status is Status.WRONG:
        return "CONFIGURE"
    if plan.is_manual:
        return "MANUAL"
    if report.stage.id in {"first-push", "site"}:
        return "PUBLISH"
    if report.stage.id in _BOOTSTRAP_CONFIGURE_STAGES:
        return "CONFIGURE"
    if report.stage.id in _BOOTSTRAP_INSTALL_STAGES:
        return "INSTALL" if report.result.status is Status.MISSING else "REPAIR"
    if report.result.status is Status.WRONG:
        return "REPAIR"
    return "INSTALL" if plan.commands else "MANUAL"


def _bootstrap_status(text: str, status: Status) -> str:
    """Make faults and outstanding work distinct without changing log text."""
    if status is Status.WRONG:
        return click.style(text, fg="bright_magenta", bold=True)
    if status in {Status.MISSING, Status.BLOCKED, Status.UNKNOWN}:
        return click.style(text, fg=_WARNING_COLOUR, bold=True)
    if status is Status.WARNING:
        return click.style(text, fg=_WARNING_COLOUR, bold=True)
    return text


def _bootstrap_error(text: str) -> str:
    """Style an actual prodockit bootstrap failure, while Click keeps redirected logs plain."""
    return click.style(text, fg="bright_magenta", bold=True)


def _bootstrap_warning(text: str) -> str:
    """Style a waiting or action-required message separately from failures."""
    return click.style(text, fg=_WARNING_COLOUR, bold=True)


def _bootstrap_work_summary(reports: Sequence[StageReport]) -> str:
    """Compact counts of the kinds of outstanding work in this pass."""
    order = ("INSTALL", "UPGRADE", "CONFIGURE", "REPAIR", "ARCHIVE", "CHOOSE", "MANUAL", "PUBLISH")
    counts = dict.fromkeys(order, 0)
    for report in reports:
        if report.needs_work and report.plan is not None:
            action = _bootstrap_action(report)
            counts[action] = counts.get(action, 0) + 1
    return " · ".join(f"{count} {action.lower()}" for action in order if (count := counts[action]))


def _bootstrap_journal(
    context: Context,
    reports: Sequence[StageReport],
    config_path: Path | None,
) -> BootstrapRunJournal | None:
    """Start the recovery record for an apply run, if it has a location."""
    if not context.guided or config_path is None:
        return None
    stages = []
    for report in reports:
        status = {
            Status.OK: "satisfied",
            Status.WARNING: "warning",
            Status.BLOCKED: "waiting",
            Status.UNKNOWN: "unknown",
        }.get(report.result.status, "planned")
        stages.append(
            {
                "id": report.stage.id,
                "summary": report.stage.summary,
                "status": status,
                "detail": report.result.detail,
                "action": (
                    _bootstrap_action(report)
                    if report.needs_work and report.plan is not None
                    else ""
                ),
            }
        )
    path = bootstrap_report_path(config_path)
    journal = BootstrapRunJournal(
        path,
        version=__version__,
        config_path=config_path,
        resume=["prodockit", "bootstrap", "--config", str(config_path), "--apply"],
        stages=stages,
    )
    if journal.error is None:
        keep_out_of_git(
            path,
            reason="Local prodockit bootstrap recovery state; do not commit.",
        )
    return journal


def _resume_command(context: Context, config_path: Path | None) -> str:
    """The rerun that preserves this command and its chosen configuration."""
    if not context.guided:
        return "prodockit bootstrap --apply"
    if config_path is None:
        return "prodockit bootstrap --apply"
    return f'prodockit bootstrap --config "{config_path}" --apply'


class _BootstrapCommandProgress:
    """Keep a quiet install visibly alive without hiding its failures."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = 0.0
        self._label = ""
        self._interactive = bool(sys.stdout.isatty())

    def __call__(self, event: str, number: int, total: int, command: list[str]) -> None:
        if event == "start":
            self._started = time.monotonic()
            self._label = f"command {number}/{total}: {_readable_command(command, 64)}"
            self._stop.clear()
            if not self._interactive:
                click.echo(f"  Working on {self._label} ...")
                return
            line = f"  ⠋ Working on {self._label} (0s)"
            click.echo(line, nl=False)
            self._thread = threading.Thread(target=self._pulse, daemon=True)
            self._thread.start()
            return

        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.2)
            self._thread = None
        elapsed = max(0, round(time.monotonic() - self._started))
        result = "failed" if event == "failed" else "done"
        prefix = "\r  " if self._interactive else "  "
        finished = f"  {self._label} - {result} ({elapsed}s)"
        clear = "\x1b[K" if self._interactive else ""
        click.echo(f"{prefix}{finished.removeprefix('  ')}{clear}")

    def _pulse(self) -> None:
        frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
        frame = 0
        while not self._stop.wait(0.2):
            elapsed = max(0, round(time.monotonic() - self._started))
            line = f"  {frames[frame % len(frames)]} Working on {self._label} ({elapsed}s)"
            click.echo(f"\r{line}\x1b[K", nl=False)
            frame += 1


def _echo_captured_stderr(error: Exception) -> None:
    """Prints the failing external tool's own stderr, when the exception
    carried it.

    `PdfBuildError` and `SourceBundleError` both capture the stderr of the
    process that failed - `pandoc`, and through it whichever PDF engine
    pandoc invoked - and this used to print only the exception's message.
    That message names a command and an exit code and nothing else, so the
    single most useful thing prodockit knows about the failure was
    collected and then discarded.

    What that cost, concretely: a reader following the User Guide on a
    clean macOS machine got `pandoc exited with status 43` and no more.
    Status 43 is pandoc's `PandocPDFError`, meaning the PDF engine failed
    rather than pandoc itself, and the engine's own message said WeasyPrint
    could not load `libgobject-2.0-0`, named the four libraries it needs,
    and linked its installation instructions. All of that was already in
    hand (prodockit-extensions#188).

    Printed whole rather than summarised. The interesting part of a pandoc
    failure is usually the *end* - warnings come first and the traceback
    last - so a head-truncated excerpt would hide exactly the useful part,
    and there is no other way for a caller to get at it.
    """
    stderr = str(getattr(error, "stderr", "") or "").strip()
    if not stderr:
        return
    click.echo("", err=True)
    click.echo("Output from the failing command:", err=True)
    click.echo(stderr, err=True)


def _show_inventory(ctx: click.Context, option: click.Parameter, enabled: bool) -> None:
    if not enabled or ctx.resilient_parsing:
        return
    import json

    from prodockit.inventory import cyclonedx, licence_lines

    try:
        bom = cyclonedx()
    except (OSError, ValueError, RuntimeStoreError, RuntimeProviderUnavailableError) as error:
        raise click.ClickException(str(error)) from error
    if option.name == "sbom":
        click.echo(json.dumps(bom, indent=2))
    else:
        click.echo("\n".join(licence_lines(bom)))
    ctx.exit()


# `message="%(version)s"` prints the bare version, matching what
# `zensical --version` does - these two are normally installed and
# reported together, and click's own default ("prodockit, version X.Y.Z")
# would need parsing to compare them.
@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, "--version", message="%(version)s")
@click.option(
    "--license", is_flag=True, is_eager=True, expose_value=False, callback=_show_inventory,
    help="List component licences and exit.",
)
@click.option(
    "--sbom", is_flag=True, is_eager=True, expose_value=False, callback=_show_inventory,
    help="Write a CycloneDX JSON software bill of materials and exit.",
)
@click.option(
    "--portable", "-p", is_flag=True,
    help="Use experimental source preparation and generation outputs.",
)
@click.option("--ordinary", is_flag=True, help="Use the ordinary Zensical build path.")
@click.pass_context
def main(ctx: click.Context, portable: bool = False, ordinary: bool = False) -> None:
    """prodockit - extensions for Zensical needed for professional and
    academic documentation."""
    ctx.ensure_object(dict)
    if portable and ordinary:
        raise click.UsageError("choose either --portable or --ordinary")
    ctx.obj["portable"] = portable
    ctx.obj["ordinary"] = ordinary
    if portable and ctx.invoked_subcommand not in {"prepare", "build", "serve", "validate", "pdf"}:
        raise click.UsageError(
            "--portable/-p currently supports prepare, build, serve, validate and pdf only; "
            "omit it for the existing approach."
        )


register_commands(main)


#: Host, name, login ID, assessed - then three more when it is assessed
#: (course, stage, year), or two when it is not (namespace, repository
#: name).
_SURREY_QUESTIONS_ASSESSED = 7
_SURREY_QUESTIONS_UNASSESSED = 6

#: The hosts offered by bootstrap, in the order a first-time reader sees
#: them. Surrey remains first because it is the existing default; GitHub
#: precedes the public GitLab service to match the requested menu (#534).
_HOST_OPTIONS = ("gitlab.surrey.ac.uk", "github.com", "gitlab.com")


def _ask_surrey(config: BootstrapConfig) -> None:
    """The short path for Surrey's GitLab (prodockit-extensions#420).

    Three questions, or four when the work is assessed, in place of five
    - because a student's email, GitLab username, group and repository
    name all follow from their login ID and course code. Every answer
    that can be derived is one fewer chance to type a namespace that does
    not exist and find out six stages later.
    """
    # Numbered against the assessed total until the answer to "assessed"
    # is known - that path asks one more question than the other, and it
    # reads as the default the same way `click.confirm`'s own default
    # does.
    login = surrey.login_id(
        click.prompt(
            f"3/{_SURREY_QUESTIONS_ASSESSED} Enter the 6 character email ID used "
            "for your Surrey login. For example, if your login ID is "
            "`ab1234@surrey.ac.uk`, enter `ab1234`"
        )
    )
    # Asked before the course code, not after: unassessed work never uses
    # a course code, so asking it first meant answering a question whose
    # answer was then thrown away (#458).
    assessed = click.confirm(
        f"4/{_SURREY_QUESTIONS_ASSESSED} Is this an assessed assignment?",
        default=True,
    )
    assessment = surrey.Assessment.not_assessed()
    course = ""
    year = ""
    namespace = ""
    project = ""
    if assessed:
        course = surrey.course_code(
            click.prompt(f"5/{_SURREY_QUESTIONS_ASSESSED} Your course code, e.g. `comm058`")
        )
        click.echo("")
        for number, name, _suffix in surrey.STAGES:
            click.echo(f"    {number}. {name}")
        while True:
            try:
                assessment = surrey.Assessment.at_stage(
                    click.prompt(
                        f"6/{_SURREY_QUESTIONS_ASSESSED} Which stage is it being "
                        "assessed at? [1, 2 or 3]"
                    )
                )
                break
            except ValueError:
                click.echo("  Type 1, 2 or 3.\n", err=True)
        click.echo("")
        while True:
            # The stage menu just shown introduces SRA and LSA before the
            # academic-year question refers to their subgroups (#437).
            year = surrey.module_year(
                click.prompt(
                    f"7/{_SURREY_QUESTIONS_ASSESSED} In which year does the academic "
                    "year start? For example, enter 2026 for 2026-27. "
                    "SRA and LSA use that same starting year.",
                    default=surrey.default_year(),
                    show_default=True,
                )
            )
            if year:
                break
            click.echo("  Four figures, e.g. 2026.\n", err=True)
    else:
        # Said rather than left to be noticed: the count changes here,
        # the same way it does when the host turns out to be Surrey's
        # GitLab above - a reader who saw "4/7" is owed the reason the
        # next question reads "5/6".
        click.echo(
            f"\n  Unassessed work has no course-derived group or attempt, so "
            f"this is {_SURREY_QUESTIONS_UNASSESSED} questions rather than "
            f"{_SURREY_QUESTIONS_ASSESSED}.\n"
        )
        # Unassessed work has no cohort group to go to and no attempt to
        # record, so neither is asked for. Both of these are offered as
        # the ordinary answer and typed over only by somebody who wants
        # something else.
        namespace = click.prompt(
            f"5/{_SURREY_QUESTIONS_UNASSESSED} The group or namespace the project lives under",
            default=login,
            show_default=True,
        ).strip()
        project = click.prompt(
            f"6/{_SURREY_QUESTIONS_UNASSESSED} The name of the repository, and "
            "of the folder it lands in here",
            default=f"report-{login}",
            show_default=True,
        ).strip()

    config.username = login
    config.email = surrey.email_for(login)
    config.namespace = namespace or surrey.namespace_for(course, login, assessment, year)
    config.project_name = project or surrey.project_name_for(course, login, year, assessment)
    config.project_dir = f"./{config.project_name}"

    # Bulleted rather than numbered: these are three facts to note, not
    # three things to do, and numbering them invites someone to look for
    # a step 4.
    click.echo("")
    click.echo(click.style("Note these down:", bold=True))
    for fact in (
        f"Your GitLab repository will be in the group or namespace {config.namespace}.",
        f"Your repository, and the folder it lands in here, will be {config.project_name}.",
        f"Commits will be signed {config.full_name} <{config.email}>.",
    ):
        click.echo(_wrapped(f"* {fact}", first="  ", rest="    "))


def _ask_each(
    config: BootstrapConfig,
    questions: list[tuple[str, str]],
    *,
    offset: int,
    total: int,
) -> None:
    """Asks `questions` in order, storing each answer as it comes.

    Numbered against `total` rather than against its own length, so two
    passes over one list still count up to the same end. Eight unnumbered
    questions read as an open-ended interrogation; "3/8" says how much is
    left, and matches how the stages themselves are reported.
    """
    for position, (key, question) in enumerate(questions, start=offset + 1):
        # Asked here rather than mid-run. A prompt during `--apply` is
        # answered once and forgotten, so a rerun asks again, and
        # declining leaves a stage undone with nowhere to go. Recorded as
        # configuration, the decision survives, shows in the report as a
        # setting rather than an inference, and leaves nothing surprising
        # to decide while commands are running
        # (prodockit-extensions#332).
        #
        # Asked in its own shape, with every path named - so the
        # free-text prompt below is skipped rather than asked a second
        # time in worse words.
        answered_here = key == "source_url" and not config.source_url.strip()
        if answered_here and _explain_existing_project(config):
            continue
        while True:
            # `default_for` fills a blank answer from one already given, so
            # a first run still has something sensible to press Enter on.
            if key == "host":
                current = resolve_host(default_for(config, key))
                default_choice = (
                    str(_HOST_OPTIONS.index(current.hostname) + 1)
                    if current is not None and current.hostname in _HOST_OPTIONS
                    else "1"
                )
                click.echo(f"{position}/{total} {question_for(config, key, question)}")
                for number, hostname in enumerate(_HOST_OPTIONS, start=1):
                    click.echo(f"  {number}. {hostname}")
                click.echo("")
                choice = click.prompt(
                    "  Select a git service",
                    type=click.Choice(["1", "2", "3"]),
                    default=default_choice,
                    show_choices=False,
                    show_default=True,
                )
                answer = _HOST_OPTIONS[int(choice) - 1]
            else:
                answer = click.prompt(
                    f"{position}/{total} {question_for(config, key, question)}",
                    default=default_for(config, key),
                    show_default=True,
                ).strip()
            # The host is asked first precisely so an unusable answer is
            # caught here, rather than after five more questions about a
            # setup that cannot be built (#255).
            problem = _host_answer_problem(answer) if key == "host" else None
            if problem is None:
                break
            click.echo(f"  {problem}\n", err=True)
        # Fed back in as it is given, so a later question can default off
        # an earlier answer.
        setattr(config, key, answer)


def _ask_for_configuration(
    config: BootstrapConfig, *, only: list[str] | None = None
) -> BootstrapConfig:
    """Asks the configuration questions, storing each answer as it comes.

    `only` narrows it to particular fields - used when a run finds a
    couple of answers missing and asks just for those, rather than making
    someone walk the whole list again to fill one gap.

    With `only` unset every field is re-asked, as #217 requires: pressing
    Enter through keeps what is already there, so confirming an unchanged
    setup costs a few keystrokes rather than an edit.

    The host decides what follows it. Surrey's GitLab derives five of
    these answers from three questions of its own, so the list is chosen
    *after* the host is known rather than before
    (prodockit-extensions#420).
    """
    click.echo("\nPress Enter to keep the value in brackets.\n")
    if only is not None:
        wanted = [(k, q) for k, q in PROMPTS if k in only]
        # `source_url` is never reported missing - blank is a valid answer
        # - so a run filling in a few gaps skipped the question about an
        # existing project entirely, and ended without the summary that
        # goes with it. Included whenever it has no answer yet (#344).
        if not config.source_url.strip():
            wanted += [(k, q) for k, q in PROMPTS if k == "source_url"]
        _ask_each(config, wanted, offset=0, total=len(wanted))
        config.project_dir = str(config.resolved_project_dir(Path.home()))
        return config

    asked = dict(PROMPTS)
    # Numbered against the general list, because the shorter one is not
    # known to apply until this is answered.
    _ask_each(config, [("host", asked["host"])], offset=0, total=len(PROMPTS))
    if surrey.applies_to(config.host):
        # Said rather than left to be noticed: the count changes here, and
        # a reader who saw "1/8" is owed the reason it is now "2/5".
        click.echo(
            f"\n  {config.host} fills in the rest from your login ID and course "
            f"code, so this is {_SURREY_QUESTIONS_ASSESSED} questions rather "
            f"than {len(PROMPTS)}.\n"
        )
        _ask_each(
            config,
            [("full_name", asked["full_name"])],
            offset=1,
            total=_SURREY_QUESTIONS_ASSESSED,
        )
        _ask_surrey(config)
    else:
        rest = [(k, q) for k, q in PROMPTS if k != "host"]
        _ask_each(config, rest, offset=1, total=len(PROMPTS))
    # Stored absolute, though offered relative: `./report` is the clearest
    # thing to *read* at the prompt, and the worst thing to *keep* - it
    # would mean something different the next time bootstrap ran from
    # somewhere else.
    config.project_dir = str(config.resolved_project_dir(Path.home()))
    return config


def _took(seconds: float) -> str:
    """How long that was, in the units a reader would use out loud.

    Seconds up to a minute, then minutes and seconds - a PDF build is
    usually tens of seconds and occasionally several minutes, and
    "182.4s" makes a reader do the division themselves.
    """
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, remainder = divmod(round(seconds), 60)
    return f"{minutes}m {remainder}s"


def _wrapped(text: str, *, first: str = "  ", rest: str = "  ") -> str:
    """A paragraph wrapped to the width, however long its values are.

    Written with hardcoded line breaks to begin with, which only line up
    for one length of project name: a longer one overflowed the first
    line and left the others short. The values here - a namespace, a
    project, a hostname - are exactly the parts that vary.
    """
    return textwrap.fill(
        " ".join(text.split()),
        width=78,
        initial_indent=first,
        subsequent_indent=rest,
        # A repository name is one thing, not a phrase. Left to itself
        # textwrap splits on the hyphens inside it, so
        # `report-linux-v2` could arrive as `report-linux-` on one line
        # and `v2` on the next - unreadable, and worse, uncopyable.
        break_long_words=False,
        break_on_hyphens=False,
    )


def _explain_existing_project(config: BootstrapConfig) -> bool:
    """Puts the choice about where the project comes from, and records it.

    The template is always one of the answers, named rather than implied.
    It is what happens when nothing else is chosen, and a reader who
    cannot see it among the options has to infer it from the absence of
    anything else - which is how the silent version of this decision went
    unnoticed in the first place (prodockit-extensions#332).

    Where a repository already has content, both of the other answers
    clone it: the difference is what becomes of its history and its
    remote, which is the only part there is to decide. "Existing project
    or template" framed that wrongly - somebody starting again still
    wants the contents that are already there.

    No default. One answer deletes commits that cannot be recovered, and
    none of them is safe enough to be taken by pressing Enter.
    """
    try:
        context = build_bootstrap_context(config, guided=True)
    except UnsupportedHostError:
        # Nothing can be asked about a host that cannot be used. The
        # ordinary prompt runs instead, and the host stage refuses later.
        return False
    # Qualified with the namespace: `report-windows-v1` alone is not
    # something `git clone` can resolve, and the reader should see the
    # same shape they would type themselves.
    name = f"{config.namespace.strip()}/{config.project_name.strip()}"
    host = config.host

    # "Cannot tell" is not "not there". On a machine with no SSH key yet
    # - which is every machine, before stage 3 - `git ls-remote` fails on
    # authentication, and saying the project does not exist told a reader
    # their work was missing when it was on the host in front of them
    # (prodockit-extensions#344).
    if project_on_host(context) is None:
        click.echo("")
        click.echo(
            _wrapped(
                f"Could not check whether {name} exists on {host} - this machine "
                "cannot reach it yet, which is what the SSH stages set up. The "
                "template will be used for the contents, and you can run "
                "--configure again afterwards to choose differently."
            )
        )
        click.echo("")
        config.source_url = ""
        config.history = ""
        return True

    if not own_project_has_content(context):
        # No decision here, because there is nothing to decide between: an
        # empty repository has no contents to keep, and cloning it would
        # leave no zensical.toml, no requirements.txt and no tools/ - every
        # later stage would fail on the absence.
        #
        # The permissions an issued repository carries are not lost by
        # this. They belong to the repository on the host, and the remote
        # stage points `origin` at it either way - so a student's work
        # still lands where their instructor can see it and their
        # classmates cannot. Said out loud, because "the template will be
        # used" on its own reads as though the issued repository were
        # being ignored.
        state = "is empty" if own_project_exists(context) else "does not exist yet"
        click.echo("")
        click.echo(
            _wrapped(
                f"{name} {state} on {host}, so the template will be used for the "
                f"contents. Your work will still be pushed to {name}, which keeps "
                "whatever permissions were set on it."
            )
        )
        click.echo("")
        config.source_url = ""
        config.history = ""
        return True

    if context.guided:
        config.source_url = name
        config.history = "keep"
        click.echo("")
        click.echo(
            _wrapped(
                f"Option 1 selected automatically: {name} has work on {host}, so "
                "prodockit bootstrap will clone the full repository and keep its existing commit "
                "history and origin."
            )
        )
        click.echo("")
        return True

    click.echo("")
    click.echo(_wrapped(f"{name} already exists on {host} and has content in it."))
    click.echo(_wrapped("Do you want to:"))
    click.echo("")
    for number, option in enumerate(
        (
            f"clone the full repo {name!r}, then leave the existing git records "
            "and sync origin unchanged",
            f"clone the full repo {name!r}, then delete the existing git records "
            "and set up a new remote repo",
            "start from the template in a new repository of your own. Choose this "
            f"only if {name} is not the repository your work belongs in - a "
            "repository issued to you carries the permissions that decide who can "
            "read it, and a new one will not have them.",
        ),
        start=1,
    ):
        click.echo(_wrapped(option, first=f"  {number}. ", rest="     "))
    click.echo("")
    choice = click.prompt(
        "  Select 1, 2 or 3", type=click.Choice(["1", "2", "3"]), show_choices=False
    )
    if choice == "3":
        config.source_url = ""
        config.history = ""
    else:
        # Both clone the repository; only its history differs.
        config.source_url = name
        config.history = "keep" if choice == "1" else "reset"
    click.echo("")
    return True


def _host_answer_problem(answer: str) -> str | None:
    """Why this host answer will not do - its name, or its silence.

    Both halves are asked here rather than later. A name that cannot work
    is cheap to catch; a host that cannot be *reached* is worth catching
    because the alternative is discovering it at stage 6, after a key has
    been made and uploaded - and "could not reach it" looks nothing like
    "it rejected your key", which is a confusion these stages have
    already produced three times.

    Re-asking with the same answer is a real retry, not a loop: a
    university GitLab is often reachable only over a VPN, so connecting
    one and pressing Enter is exactly the fix.
    """
    if (problem := host_problem(answer)) is not None:
        return problem
    if (unreachable := connection_problem(answer)) is not None:
        return (
            f"{unreachable}.\n"
            "  If this host is only reachable from your university network, "
            "connect the VPN and press Enter to try again."
        )
    return None


def _is_interactive() -> bool:
    """Whether there is a human to answer a prompt.

    A named function rather than an inline `sys.stdin.isatty()` so it is
    one thing to reason about - and one thing to override in a test,
    where the runner substitutes its own stdin and an inline check would
    read whatever that happened to be.
    """
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):  # pragma: no cover - closed stream
        return False


def _offer_to_fill_gaps(config: BootstrapConfig, path: Path) -> tuple[BootstrapConfig, bool]:
    """Offers to ask for whatever is missing, rather than naming a file.

    Telling a first-time reader a value is "not set in your bootstrap
    config" points them at a file they may have no idea how to edit -
    and editing TOML by hand is exactly the kind of step this command
    exists to remove. So it asks.

    Skipped when stdin is not a terminal: a scripted or piped run must
    report and exit rather than block on a prompt nobody can answer.

    Returns the config and whether a *whole* configuration was answered
    here, which the caller stops on: twenty stage lines printed
    after it scroll the namespace and repository name off the screen, and
    those are the two things a reader has to take to a website
    (prodockit-extensions#433).
    """
    blank = missing_keys(config)
    answered_in_full = False
    # `host` has a default, so it is never *empty* and never reported
    # missing - which is right for somebody who has a stored answer, and
    # wrong for somebody who has never been asked. On a first run there is
    # no file yet, and the host decides everything below it, so it is
    # asked here too rather than only by `--configure`
    # (prodockit-extensions#279).
    if blank and not path.exists():
        blank = ["host", *blank]
    if not blank:
        return config, answered_in_full
    if not _is_interactive():
        click.echo(
            f"Not configured yet ({', '.join(blank)}). Run `prodockit bootstrap "
            "--configure` to answer the questions.\n",
            err=True,
        )
        return config, answered_in_full

    click.echo(f"Some details are not set yet: {', '.join(blank)}.")
    if not click.confirm("Answer them now?", default=True):
        click.echo("Carrying on - activities needing them will show as unknown.\n")
        return config, answered_in_full
    # Nothing set at all is the configure arriving by a different door,
    # not a repair - so it is asked as one. Passing the fields by name
    # took the general eight questions, which is how the path written for
    # Surrey students became the one path a student's first run never
    # took (prodockit-extensions#430).
    everything = {key for key, _ in PROMPTS} - {"source_url"}
    first_run = everything <= set(blank)
    answered_in_full = first_run
    config = _ask_for_configuration(config, only=None if first_run else blank)
    save_bootstrap_config(path, config)
    keep_out_of_git(path)
    click.echo(f"\nSaved to {path}\n")
    return config, answered_in_full


def _first_meaningful_line(text: str) -> str:
    """The most useful single line of a tool's error output.

    Git prefixes its remote errors with banner lines of `=====` and blank
    `remote:` markers, so printing the lot buries the one sentence that
    matters in eight lines of decoration.

    Warnings are skipped while any other line remains, because a warning
    is by definition not the thing that failed. apt opens with one every
    time it is run from a script:

        WARNING: apt does not have a stable CLI interface. Use with
        caution in scripts.

        E: Unsupported file ./code.deb given on commandline

    Reporting the first of those as the failure said nothing about what
    went wrong and sent the reader looking at their scripting (#233).
    """
    meaningful = []
    for line in text.splitlines():
        cleaned = line.replace("remote:", "").strip().strip("=").strip()
        if cleaned and not set(cleaned) <= {"=", "-"}:
            meaningful.append(cleaned)
    for line in meaningful:
        if not line.upper().startswith("WARNING"):
            return line
    if meaningful:  # nothing but warnings - then a warning is the best there is
        return meaningful[0]
    return text.strip().splitlines()[0] if text.strip() else "no output"


def _readable_command(command: Sequence[str], limit: int = 110) -> str:
    """One command, fit to be read rather than executed.

    A command carrying a whole script as one argument - `python -c`,
    `bash -c` - prints as a wall of source and asks the reader to approve
    it (prodockit-extensions#261). The script becomes a placeholder; the
    reader who wants the exact text has `--dry-run`, which is what that
    is for.
    """
    if len(command) >= 6 and command[1] == "-c" and "DYLD_FALLBACK_LIBRARY_PATH" in command[2]:
        return (
            f"update {command[3]} so activated project shells use "
            f"DYLD_FALLBACK_LIBRARY_PATH={command[5]}"
        )

    parts = []
    for argument in command:
        if "\n" in argument:
            first = argument.strip().splitlines()[0]
            parts.append(f"<script: {first[:40]}...>")
        else:
            parts.append(argument)
    rendered = " ".join(parts)
    if len(rendered) > limit:
        return rendered[: limit - 1] + "…"
    return rendered


def _announce_apply(
    context: Context,
    outstanding: int,
    reports: Sequence[StageReport] = (),
) -> None:
    """Says what is about to happen, before it starts happening.

    `--apply` opened straight into `[1/11] Visual Studio Code`, which
    tells a reader which step they are on and nothing about what they
    have started or where it will land
    (prodockit-extensions#258). Three facts are worth having before the
    first prompt: what this is, where it is working, and that the two
    things it cannot check for itself are as the reader intends.
    """
    click.echo("")
    click.echo(
        click.style(
            f"prodockit {__version__} - setting up this machine and a prodockit-template project",
            bold=True,
        )
    )
    click.echo("")
    # Which prodockit this is, not only which version it claims to be.
    # A report arrived showing commands that the version named in its own
    # header had not contained for a release - an older install, further
    # up PATH, in a shell that had never been reopened. The version alone
    # could not have shown that; the path does
    # (prodockit-extensions#399).
    click.echo(f"  Running:  {Path(sys.argv[0]).name} from {Path(prodockit.__file__).parent}")
    click.echo(f"  Host:     {context.host.hostname}")
    click.echo(f"  Project:  {context.config.resolved_project_dir(context.home)}")
    click.echo(f"  To do:    {outstanding} of {len(STAGES)} activities")
    if context.guided and reports:
        summary = _bootstrap_work_summary(reports)
        if summary:
            click.echo(f"  Work:     {summary}")
    project_environment_activity = next(
        position
        for position, stage in enumerate(STAGES, start=1)
        if stage.id == "project-env"
    )
    click.echo("")
    click.echo(
        "  Run this from the setup directory containing .pdkboot.toml. The project\n"
        "  shown above will be created beneath it. Use the virtual environment\n"
        f"  prodockit itself is installed in - activity {project_environment_activity} "
        "builds the project's own.\n"
        "  Nothing is changed without asking first."
    )
    click.echo("")


def _apply_outstanding(
    context: Context, reports: list[StageReport], config_path: Path | None = None
) -> None:
    """Applies the stages that need it, asking before each.

    A stage whose work is *yours* - the two browser steps - is retried
    rather than failed. Checking too early is the normal case, not an
    error: you cannot create a project on a website and have it exist
    before you have done it. Exiting at that point threw away every stage
    already completed and made the reader start again.
    """
    journal = _bootstrap_journal(context, reports, config_path)
    if journal is not None and journal.error is not None:
        click.echo(f"Warning: recovery report unavailable: {journal.error}", err=True)
        journal = None

    outstanding = [r for r in reports if r.needs_work and r.plan is not None]
    if not outstanding:
        if journal is not None:
            journal.settle()
        click.echo("Nothing to do - every activity is either set up or waiting on configuration.")
        if journal is not None:
            click.echo(f"Recovery report: {journal.path}")
        return

    _announce_apply(context, len(outstanding), reports)
    if journal is not None:
        click.echo(f"  Report:   {journal.path}")
        click.echo("")
    try:
        _work_through(context, reports, config_path, journal)
    except _StartAgain as done_but_unseen:
        if journal is not None:
            journal.finish("waiting")
        # A new process must verify this activity; do not claim it is done.
        click.echo("")
        click.echo(_bootstrap_warning(f"  {done_but_unseen} needs a new run to verify."))
        click.echo("  No later activities were started.")
        click.echo("")
        resume_command = _resume_command(context, config_path)
        click.echo(f"Run `{resume_command}` again to carry on from here.")
        click.echo("Use the environment and recovery instructions shown above.")
        return
    except (KeyboardInterrupt, click.Abort):
        if journal is not None:
            journal.finish(
                "interrupted",
                failure={
                    "stage": journal.data["current_stage"],
                    "message": "run interrupted by the user",
                },
            )
        click.echo("\nInterrupted. No later activities were started.", err=True)
        if journal is not None:
            click.echo(f"Recovery report: {journal.path}", err=True)
        raise
    except SystemExit:
        if journal is not None and journal.data["status"] == "running":
            journal.finish(
                "failed",
                failure={
                    "stage": journal.data["current_stage"],
                    "message": "stage did not complete",
                },
            )
        raise
    if journal is not None:
        journal.settle()
    click.echo("")
    click.echo("Finished. Run `prodockit bootstrap` to confirm.")
    if context.guided and context.platform == WINDOWS:
        project = context.config.resolved_project_dir(context.home)
        from prodockit.windows_terminal import restart_banner

        restart_banner(project)
    if journal is not None:
        click.echo(f"Recovery report: {journal.path}")


def _work_through(
    context: Context,
    reports: list[StageReport],
    config_path: Path | None,
    journal: BootstrapRunJournal | None = None,
) -> None:
    """Each stage in turn, asking before it acts on any of them."""

    # Every stage, not just the ones needing work. A run that skipped the
    # rest silently jumped from `[1/17] Git` to `[2/17] SSH keypair` while
    # actually being at stages 2 and 3 of nineteen - so the numbers agreed
    # with nothing the reader could check, and the stages already set up
    # were invisible rather than reassuring
    # (prodockit-extensions#284).
    total = len(reports)
    shown_phase: tuple[int, str] | None = None
    for number, report in enumerate(reports, start=1):
        # Asked again, here, rather than trusting the pass taken before
        # any of this ran. Earlier stages change the machine the later
        # ones are about: "where the project comes from" was decided
        # before there was an SSH key, found nothing on the host, and
        # reported `ok` - so the question was skipped on the very run
        # that had just made the host reachable
        # (prodockit-extensions#351).
        #
        # Within a pass the memo makes a repeat free; between stages it
        # must not, which is what dropping it here buys.
        forget_contacts(context)
        result = report.stage.check(context)
        plannable = result.needs_work and result.status not in (Status.UNKNOWN, Status.BLOCKED)
        report = StageReport(
            stage=report.stage,
            result=result,
            plan=report.stage.plan(context) if plannable else None,
        )
        phase = _bootstrap_phase(report.stage.id) if context.guided else None
        if phase is not None and phase != shown_phase:
            phase_number, phase_name = phase
            click.echo("")
            boundary = click.style("═" * 78, fg="bright_blue")
            click.echo(boundary)
            click.echo(
                click.style(
                    f"Phase {phase_number}/{len(_BOOTSTRAP_PHASES)} — {phase_name}",
                    bold=True,
                    fg="bright_blue",
                )
            )
            click.echo(boundary)
            shown_phase = phase
        if not report.needs_work:
            if journal is not None:
                journal.stage(
                    report.stage.id,
                    "warning" if result.status is Status.WARNING else "satisfied",
                    detail=report.result.detail,
                )
            # With the detail, as the report itself prints it. Without
            # it, "ok" said nothing about *why* - and for the stage that
            # decides where the project comes from, "searched and found
            # nothing" and "never managed to look" read identically
            # (#356).
            detail = f" - {report.result.detail}" if report.result.detail else ""
            symbol = "WARN" if result.status is Status.WARNING else "ok  "
            line = f"{number:2}  {symbol}  {report.stage.summary}{detail}"
            click.echo(_bootstrap_status(line, result.status))
            continue
        if report.plan is None:
            # Distinguish a stage whose state is unknown from one waiting on
            # a prerequisite. Both have no safe action, but the reader needs
            # different information to recover.
            detail = f" - {report.result.detail}" if report.result.detail else ""
            symbol = "WAIT" if context.guided and report.result.status is Status.BLOCKED else "?   "
            line = f"{number:2}  {symbol}  {report.stage.summary}{detail}"
            click.echo(_bootstrap_status(line, report.result.status))
            if journal is not None:
                journal.stage(
                    report.stage.id,
                    ("waiting" if report.result.status is Status.BLOCKED else "unknown"),
                    detail=report.result.detail,
                )
            continue
        # Built now, not at the start of the run. `plan_all` computes every
        # plan before anything has been applied, so a plan that depends on
        # what an earlier stage creates was describing a machine that no
        # longer exists by the time the reader sees it.
        #
        # The SSH upload step is the case that showed it: it embeds the
        # public key, and on a fresh machine the keypair stage has not run
        # when the plans are built - so it fell back to "paste the contents
        # of ~/.ssh/id_ed25519_gitlab.pub" about a key that existed by the
        # time the step was reached (prodockit-extensions#281).
        #
        # In ``prodockit bootstrap`` this exact plan is also passed to
        # `apply_stage`: mutable or network-sensitive commands must not change
        # after the reader has reviewed and approved them. Compatibility
        # callers can still ask the public stage model to re-plan.
        plan = report.plan if context.guided else report.stage.plan(context)
        action = _bootstrap_action(report, plan) if context.guided else ""
        if journal is not None:
            journal.stage(
                report.stage.id,
                "running",
                detail=report.result.detail,
                action=action,
            )

        click.echo("")
        if context.guided:
            # A full-width boundary survives terminals without colour and
            # pasted logs. The old bold-only ``[15/23]`` line disappeared
            # among instructions and command output during long installs.
            click.echo(click.style("─" * 78, fg="blue"))
            heading = f"Activity [{number}/{total}] {report.stage.summary}"
            click.echo(click.style(heading, bold=True, fg="blue"))
        else:
            click.echo(click.style(f"[{number}/{total}] {report.stage.summary}", bold=True))
        if context.guided:
            click.echo(f"  Action:   {action}")
            current = f"  Current:  {report.result.detail or 'not yet satisfied'}"
            click.echo(_bootstrap_status(current, report.result.status))
            click.echo(f"  Goal:     {report.stage.summary}")
        elif report.result.detail:
            click.echo(f"        {report.result.detail}")
        click.echo("")

        # A plan's manual steps are ordered against its commands rather
        # than merely coexisting with them: `instructions` prepare for the
        # commands, `follow_up` finishes what they started. Both orderings
        # have shipped broken - instructions-only skipped `brew install`
        # entirely (#230), and commands-first ran the SSH probe before the
        # reader had been told to upload the key, which fails by
        # definition and ended the run (#234).
        if plan.choices:
            # A choice, not a confirmation. Rendered with no default,
            # because one of these answers deletes commits that cannot be
            # recovered (#348).
            for line in plan.instructions:
                click.echo(_wrapped(line))
            click.echo("")
            for number, option in enumerate(plan.choices, start=1):
                click.echo(_wrapped(option, first=f"  {number}. ", rest="     "))
            click.echo("")
            picked = click.prompt(
                f"  {plan.confirm}",
                type=click.Choice([str(n) for n in range(1, len(plan.choices) + 1)]),
                show_choices=False,
            )
            _record_clone_source(context.config, picked, config_path)
            if journal is not None:
                journal.stage(report.stage.id, "completed", action=action)
            click.echo("")
            continue

        if plan.instructions:
            if plan.needs_a_new_run and not result.verifiable:
                if plan.commands:
                    _show_steps(
                        "  Install these prerequisites first:",
                        [shlex.join(command) for command in plan.commands],
                    )
                _show_steps("  Restart from the correct environment:", plan.instructions)
                raise _StartAgain(report.stage.summary)
            _show_steps("  What you need to do:", plan.instructions)
            if not plan.commands:
                # Guide and verify. The stage's own check is the
                # verification, and "not finished yet" is the normal
                # answer to it, not a failure - so it asks again.
                verified = _verify_until_done(context, report.stage, plan, config_path)
                if journal is not None:
                    journal.stage(
                        report.stage.id,
                        "completed" if verified else "skipped",
                        action=action,
                    )
                if not verified:
                    click.echo("  skipped")
                continue
            if not context.guided:
                if not click.confirm(f"  {plan.confirm}", default=not plan.destructive):
                    if journal is not None:
                        journal.stage(report.stage.id, "skipped", action=action)
                    click.echo("  skipped")
                    continue
                click.echo("")
        if plan.commands:
            if plan.describe:
                click.echo("  Will do:")
                click.echo(f"    {plan.describe}")
            else:
                click.echo("  Will run:")
                for command in plan.commands:
                    click.echo(
                        _wrapped(
                            _readable_command(command, 10_000),
                            first="    ",
                            rest="      ",
                        )
                    )
            if plan.cwd:
                click.echo(f"  Working directory: {plan.cwd}")
            click.echo("")
            # Yes unless it destroys something. A reader who typed
            # `--apply` has said what they want; making them say it again
            # seventeen times, with the answer changing according to a
            # status they cannot see, is how a prompt stops being read
            # (#259).
            default_yes = not plan.destructive
            count = len(plan.commands)
            if context.guided and plan.instructions and plan.confirm:
                question = plan.confirm
            elif plan.describe:
                question = f"Apply {count} change{'s' if count != 1 else ''}?"
            else:
                question = f"Run {count} command{'s' if count != 1 else ''}?"
            if not click.confirm(f"  {question}", default=default_yes):
                if journal is not None:
                    journal.stage(report.stage.id, "skipped", action=action)
                click.echo("  skipped")
                continue

            # Get sudo's password question over with here, where there is
            # a terminal for it, rather than inside a captured subprocess
            # whose clock is running. sudo reads from /dev/tty exactly as
            # ssh does, so it asks regardless of what stdin is set to -
            # and the reader's typing time was counted against the
            # install's timeout (#243).
            if needs_sudo(plan.commands) and _is_interactive():
                click.echo("  These need administrator rights.")
                if not authenticate_sudo():
                    click.echo("  sudo was not accepted - the commands may fail.", err=True)
                click.echo("")

            # Output streams from here, so the reader can see progress -
            # but the *check* that follows is captured and can take
            # seconds (an `ssh -T` carries a ten-second connect timeout),
            # which reads as a hang right after a command has visibly
            # finished. So both ends are announced (#244).
            if context.guided and plan.needs_terminal:
                click.echo("  This command needs the terminal; its output will be shown.")
            elif context.guided:
                click.echo("  Routine command output is hidden; failures are shown in full.")
            else:
                click.echo("  Working - the commands' own output follows.")
                click.echo("")
            outcome = (
                apply_stage(
                    context,
                    report.stage,
                    plan,
                    progress=None if plan.needs_terminal else _BootstrapCommandProgress(),
                )
                if context.guided
                else apply_stage(context, report.stage)
            )
            click.echo("")
            click.echo("  Commands finished, checking the result...")
            for evidence in outcome.evidence:
                click.echo(f"  {evidence}")
            if outcome.failed is not None:
                # The command's own output has just gone past on screen,
                # so there is usually no captured stderr to summarise -
                # point at what the reader can see rather than invent a
                # sentence (#244).
                captured = "\n".join(
                    part.strip()
                    for part in (outcome.failed.stdout, outcome.failed.stderr)
                    if part.strip()
                )
                if context.guided and captured:
                    click.echo("  Command output:", err=True)
                    for line in captured.splitlines():
                        click.echo(f"    {line}", err=True)
                summary = (
                    _first_meaningful_line(outcome.failed.stderr)
                    if outcome.failed.stderr.strip()
                    else (
                        _first_meaningful_line(outcome.failed.stdout)
                        if outcome.failed.stdout.strip()
                        else f"exit status {outcome.failed.returncode}"
                    )
                )
                click.echo(_bootstrap_error(f"  failed: {summary}"), err=True)
                click.echo(
                    _bootstrap_error("  Stopping - later activities depend on this one."),
                    err=True,
                )
                advice = (
                    recovery_advice(
                        report.stage.id,
                        context.platform,
                        outcome.ran[-1] if outcome.ran else [],
                        outcome.failed,
                    )
                    if context.guided
                    else None
                )
                if advice is not None:
                    _show_steps("  Recovery:", list(advice.steps))
                if context.guided:
                    click.echo(
                        f"  Fix the problem, then run `{_resume_command(context, config_path)}` "
                        "again; "
                        "completed activities will be rechecked and skipped.",
                        err=True,
                    )
                if journal is not None:
                    journal.stage(
                        report.stage.id,
                        "failed",
                        detail=summary,
                        action=action,
                    )
                    journal.finish(
                        "failed",
                        failure={
                            "stage": report.stage.id,
                            "returncode": outcome.failed.returncode,
                            "message": summary,
                            "category": advice.category if advice is not None else "",
                            "recovery": list(advice.steps) if advice is not None else [],
                        },
                    )
                sys.exit(1)
            if outcome.ok and not plan.follow_up:
                recovered_detail = ""
                if outcome.recovered is not None:
                    recovered_detail = (
                        "command returned "
                        f"{outcome.recovered.returncode}, but the activity now verifies correctly"
                    )
                    click.echo(f"  recovered: {recovered_detail}")
                    captured = "\n".join(
                        part.strip()
                        for part in (
                            outcome.recovered.stdout,
                            outcome.recovered.stderr,
                        )
                        if part.strip()
                    )
                    if captured:
                        click.echo("  Command output:")
                        for line in captured.splitlines():
                            click.echo(f"    {line}")
                if journal is not None:
                    journal.stage(
                        report.stage.id,
                        "completed",
                        detail=recovered_detail,
                        action=action,
                    )
                click.echo("  done")
                continue
            if plan.follow_up:
                # The commands did their half; this is the half only a
                # human can do - the VS Code shell command after
                # `brew install` put the application there (#230).
                _show_steps("  commands ran — one more step:", plan.follow_up)
            elif not plan.instructions:
                detail = outcome.verified.detail if outcome.verified else "unknown"
                click.echo(f"  ran, but still not right: {detail}", err=True)
                if context.guided:
                    click.echo(
                        f"  Fix the problem, then run `{_resume_command(context, config_path)}` "
                        "again; "
                        "completed activities will be rechecked and skipped.",
                        err=True,
                    )
                if journal is not None:
                    journal.stage(
                        report.stage.id,
                        "failed",
                        detail=detail,
                        action=action,
                    )
                    journal.finish(
                        "failed",
                        failure={"stage": report.stage.id, "message": detail},
                    )
                sys.exit(1)
            verified = _verify_until_done(context, report.stage, plan, config_path)
            if journal is not None:
                journal.stage(
                    report.stage.id,
                    "completed" if verified else "skipped",
                    action=action,
                )
            if not verified:
                click.echo("  skipped")
            continue

        # No commands and no manual steps — nothing to do for this stage.
        # Should not happen, but not worth crashing over.
        if journal is not None:
            journal.stage(report.stage.id, "skipped", action=action)
        click.echo("  nothing to do")  # pragma: no cover


def _echo_wrapped_instruction(instruction: str) -> None:
    """One `--dry-run` instruction line, keeping a multi-line step aligned."""
    first, *rest = instruction.splitlines() or [""]
    click.echo(f"        you: {first}")
    for line in rest:
        click.echo(f"             {line}")


def _echo_dry_run_command(command: Sequence[str]) -> None:
    """Show an exact command without losing indentation inside scripts."""
    rendered = " ".join(command)
    first, *rest = rendered.splitlines() or [""]
    click.echo(f"        run: {first}")
    for line in rest:
        click.echo(f"             {line}")


_BOOTSTRAP_WAIT_DETAILS = (
    "no project directory yet",
    "no project to install",
    "no clone to repoint yet",
    "no clone to set an identity in yet",
    "could not list extensions - is VS Code installed?",
)


def _bootstrap_waiting(report: StageReport) -> bool:
    """Whether a prodockit bootstrap report has no safe work until a prerequisite exists."""
    return report.result.status is Status.BLOCKED or (
        report.result.status is Status.MISSING
        and report.result.detail.startswith(_BOOTSTRAP_WAIT_DETAILS)
    )


def _report_contacts(context: Context) -> None:
    """Says how many times this pass reached the host.

    Printed rather than merely recorded because the number is the point:
    a host that stops answering after too many logins in quick succession
    is answering a question about *this tool's* behaviour, and the only
    way to tune anything later is to know what a real run costs
    (prodockit-extensions#304).

    Silent when nothing reached the host, which is the common case for a
    run that stops early on unanswered configuration.
    """
    contacts = context.contacts
    if contacts is None or not contacts.asked:
        return
    saved = f", {contacts.reused} reused" if contacts.reused else ""
    click.echo(f"{contacts.made} connection(s) to {context.host.hostname}{saved}.")


def _show_steps(title: str, steps: list[str]) -> None:
    """Prints a numbered list of things a human has to do.

    A step may span several lines - the SSH upload prints the public key
    itself between marker lines (#238) - and continuation lines are
    indented to hang under the step's text rather than under its number,
    so the block reads as one step rather than as several unnumbered
    ones.
    """
    click.echo(title)
    for number, step in enumerate(steps, start=1):
        label = f"{number}. "
        first, *rest = step.splitlines() or [""]
        click.echo(f"    {label}{first}")
        for line in rest:
            click.echo(f"    {' ' * len(label)}{line}")
    click.echo("")


def _record_clone_source(config: BootstrapConfig, picked: str, config_path: Path | None) -> None:
    """Writes down which of the three paths was chosen.

    Both of the first two clone the repository itself - the difference is
    what becomes of its history and its remote, which is the only part
    there is to decide. Saved immediately, so a rerun reads the answer
    rather than asking again.
    """
    if picked == "3":
        config.source_url = ""
        config.history = ""
    else:
        config.source_url = f"{config.namespace.strip()}/{config.project_name.strip()}"
        config.history = "keep" if picked == "1" else "reset"
    if config_path is not None:
        save_bootstrap_config(config_path, config)


class _StartAgain(Exception):
    """A step whose effect only a new run can see has just been done.

    Carries the stage it happened in, so the run can end by saying what
    to type next rather than by re-checking something that cannot have
    changed in this process (prodockit-extensions#397).
    """


def _typed_yes(question: str) -> bool:
    """A question the Enter key cannot answer.

    `[Y/n]` is answered by pressing Enter, and a reader twelve stages
    into a twenty-stage setup presses it in rhythm. For a browser
    step that means claiming to have done something they have not, and
    the run continues as though a manual stage was complete
    (prodockit-extensions#374). Typing the word costs three seconds and
    buys one moment of attention at the only points where the tool cannot
    do the work itself.

    "no" is a real answer, not a way of getting past the prompt: it
    leaves the stage outstanding and says so at the end.
    """
    while True:
        said = click.prompt(f"  {question} (yes/no)", default="", show_default=False)
        answer = said.strip().lower()
        if answer == "yes":
            return True
        if answer in {"no", "n"}:
            return False
        click.echo("  type 'yes' once it is done, or 'no' to leave it for now")


def _verify_until_done(
    context: Context,
    stage: Stage,
    plan: Plan,
    config_path: Path | None = None,
) -> bool:
    """Waits for a manual step, re-checking until it takes or you stop.

    Returns whether it ended up satisfied. A failed check here means "not
    yet", not "broken" - so it says so, and asks again.
    """
    while True:
        if plan.needs_a_new_run and not stage.check(context).verifiable:
            # Unlike a browser confirmation, a known system interpreter
            # cannot become a venv by accepting the user's word (#810).
            raise _StartAgain(stage.summary)
        if not _typed_yes(plan.confirm):
            return False
        # The reader has just been to a browser, so anything remembered
        # about the host is older than what they did. Without this the
        # retry loop replayed its first answer and "Try again?" could
        # never succeed (#321).
        forget_contacts(context)
        result = stage.check(context)
        if not result.needs_work:
            _remember_browser_confirmation(context, stage, config_path)
            click.echo("  confirmed")
            return True
        if not result.verifiable:
            # Nothing gained by asking again: this check cannot see the
            # answer from outside, whatever the reader just did (#374).
            # Their word is taken, and the stage that can prove it says
            # so at the end of the run.
            _remember_browser_confirmation(context, stage, config_path)
            click.echo(f"  taken on trust - {result.detail}")
            return True
        if plan.needs_a_new_run:
            # Asked first, answered second. A started service *is* usually
            # visible to the next command that looks - `ssh-add` opens the
            # agent's pipe afresh each time - so the check above is given
            # its chance, and a run that can carry on carries on
            # (prodockit-extensions#435).
            #
            # Only when it still cannot be seen does the run end, because
            # asking again would put the same question to the same
            # unchanged answer.
            raise _StartAgain(stage.summary)
        if result.status is Status.BLOCKED:
            # Waiting on an earlier stage, not on anything the reader can
            # do in a browser. Asking again would loop for ever on a
            # question they have already answered correctly (#336).
            click.echo(_bootstrap_warning(f"  waiting - {result.detail}"))
            return False
        click.echo(_bootstrap_error(f"  not there yet - {result.detail}"))
        if not click.confirm("  Try again?", default=True):
            return False


def _remember_browser_confirmation(
    context: Context,
    stage: Stage,
    config_path: Path | None,
) -> None:
    """Persist the site URL an author has just confirmed in a browser."""
    if not context.guided or stage.id != "site" or config_path is None:
        return
    context.config.confirmed_site_url = site_url(context)
    save_bootstrap_config(config_path, context.config)


def _shared_file_report(states: Sequence[Any], *, verbose: bool = False) -> None:
    """Print shared-file states without making pins depend on CLI internals."""

    click.echo("\nShared files")
    for state in states:
        # Imported lazily by each command; keeping this display helper
        # structural avoids importing a maintenance-only module at startup.
        target = state.file.target
        status = state.status
        label = {"current": "ok", "missing": "MISS", "different": "WRONG"}[status]
        click.echo(f"  {label:<5} {target}")
        if verbose:
            click.echo(f"        expected sha256 {state.expected_sha256}")
            actual = state.actual_sha256
            click.echo(f"        actual   sha256 {actual or 'missing'}")


def _config_value(value: object) -> str:
    """Keep resolved configuration values readable in a plain terminal."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value == []:
        return "[]"
    return str(value) if value != "" else '""'


def _echo_config_setting(key: str, value: object, source: str) -> None:
    """Render one setting without letting long HTML or file lists collide."""
    rendered = _config_value(value)
    if len(rendered) <= 28:
        click.echo(f"  {key:<36} {rendered:<28} {source}")
        return
    click.echo(f"  {key}")
    for line in textwrap.wrap(rendered, width=92) or [rendered]:
        click.echo(f"      {line}")
    click.echo(f"      Source: {source}")


@main.command("config")
@click.option(
    "-f",
    "--config-file",
    default="zensical.toml",
    show_default=True,
    help="Path to the project's Zensical configuration file.",
)
@click.option(
    "--check",
    is_flag=True,
    help="Exit non-zero for invalid settings or missing project inputs.",
)
def config_command(config_file: str, check: bool) -> None:
    """Show the Prodockit settings the project actually resolves to.

    Prodockit-owned settings are validated, then local files, navigation,
    images and renderers required by authored content are checked without
    building the site.
    Unrelated Zensical ``project.extra`` values are left alone.
    """
    from prodockit.config_diagnostics import inspect_config
    from prodockit.pdf.runtime_config import PdfRuntimeConfigError

    try:
        report = inspect_config(load_project_config(config_file))
    except (ProjectConfigError, PdfRuntimeConfigError) as error:
        raise click.ClickException(str(error)) from error

    click.echo("Prodockit configuration")
    click.echo(f"  File: {report.path}")
    current_group = ""
    for setting in report.settings:
        if setting.group != current_group:
            current_group = setting.group
            click.echo(f"\n{current_group}")
            click.echo(f"  {'Setting':<36} {'Resolved value':<28} Source")
        _echo_config_setting(setting.key, setting.value, setting.source)

    index_state = "enabled" if report.index_enabled else "disabled"
    dependency = (
        "installed"
        if report.index_dependency_available
        else "prepared automatically on first PDF use"
    )
    click.echo("\nIndex generation")
    click.echo(f"  State: {index_state}")
    click.echo(f"  Title: {report.index_title}")
    click.echo(f"  Optional support: {dependency}")

    if report.diagnostics:
        click.echo(_bootstrap_error("\nProblems"))
        for diagnostic in report.diagnostics:
            click.echo(_bootstrap_error(f"  ERROR {diagnostic.path}: {diagnostic.message}"))
        if check:
            raise click.exceptions.Exit(1)
        click.echo("\nRun `prodockit config --check` in automation to reject these problems.")
        return

    click.echo("\nConfiguration check passed; project integrity checks passed.")


def _diagnostic_phase_heading(number: int, total: int, name: str, *, err: bool) -> None:
    """Use bootstrap's prominent phase boundary for diagnostic repairs."""
    click.echo("", err=err)
    boundary = click.style("═" * 78, bold=True, fg="bright_blue")
    click.echo(boundary, err=err)
    click.echo(
        click.style(f"Phase {number}/{total} — {name}", bold=True, fg="bright_blue"),
        err=err,
    )
    click.echo(boundary, err=err)


def _diagnostic_stage_heading(number: int, total: int, summary: str, *, err: bool) -> None:
    """Use bootstrap's blue activity divider for one diagnostic finding."""
    click.echo("", err=err)
    click.echo(click.style("─" * 78, fg="blue"), err=err)
    click.echo(
        click.style(f"Activity [{number}/{total}] {summary}", bold=True, fg="blue"),
        err=err,
    )


def _render_diagnostic_repair_plan(plan: Any, *, verbose: bool, err: bool, dry_run: bool) -> None:
    """Render the immutable repair plan to the selected human stream."""
    import shlex
    import subprocess

    _diagnostic_phase_heading(1, 2 if dry_run else 3, "Inspect and plan", err=err)
    if dry_run:
        click.echo("  No decisions have been made and nothing will be changed.", err=err)
    else:
        click.echo("  The complete plan is shown before any confirmation.", err=err)
    visible = [
        candidate for candidate in plan.candidates if verbose or candidate.status != "not-needed"
    ]
    for number, candidate in enumerate(visible, 1):
        _diagnostic_stage_heading(
            number, len(visible), f"{candidate.check_id} — {candidate.summary}", err=err
        )
        status = f"  {candidate.status.upper()} — {candidate.disposition}"
        if candidate.status == "refused":
            status = _bootstrap_error(status)
        elif candidate.status in {"available", "manual"}:
            status = _bootstrap_warning(status)
        click.echo(status, err=err)
        if not candidate.choices:
            click.echo(f"  {candidate.remediation}", err=err)
            continue
        for choice in candidate.choices:
            default = " (default)" if choice.default else ""
            click.echo(f"  Option {choice.id}{default}: {choice.label}", err=err)
            if choice.command_argv is not None:
                command = (
                    subprocess.list2cmdline(choice.command_argv)
                    if sys.platform == "win32"
                    else shlex.join(choice.command_argv)
                )
                click.echo(f"      Could run: {command}", err=err)
            else:
                click.echo(f"      Could use: {choice.internal_operation}", err=err)
            if choice.affected_paths:
                click.echo(f"      Affects: {', '.join(choice.affected_paths)}", err=err)
            if choice.prerequisites:
                click.echo(f"      Requires: {', '.join(choice.prerequisites)}", err=err)
            if choice.network:
                click.echo("      Network: required", err=err)
            if choice.warning:
                click.echo(
                    _bootstrap_warning(
                        f"      {choice.warning_severity.upper()}: {choice.warning}"
                    ),
                    err=err,
                )
            click.echo(f"      Recovery: {choice.rollback}", err=err)
    counts = plan.counts
    if dry_run:
        _diagnostic_phase_heading(2, 2, "Summary", err=err)
    click.echo(
        "Plan result: "
        f"{counts['available']} available, {counts['manual']} manual, "
        f"{counts['refused']} refused, {counts['not-needed']} not needed\n",
        err=err,
    )


def _strict_diagnostic_confirmation() -> tuple[bool, str | None]:
    """Read one default-No confirmation; only the exact answer y applies."""
    click.echo("Apply this repair? [y/N]: ", nl=False, err=True)
    try:
        answer = sys.stdin.readline()
    except (OSError, ValueError):
        return False, None
    if answer == "":
        return False, None
    supplied = answer.rstrip("\r\n")
    return supplied.casefold() == "y", supplied


def _choose_diagnostic_repair(candidate: Any) -> Any:
    """Ask one numbered default-unchanged decision without granting consent."""
    click.echo(f"Decision: {candidate.check_id} — {candidate.summary}", err=True)
    for choice in candidate.choices:
        if choice.warning:
            click.echo(_bootstrap_warning(f"WARNING ({choice.id}): {choice.warning}"), err=True)
            click.echo(f"  Scope: {', '.join(choice.affected_paths)}", err=True)
            click.echo(f"  Network: {'required' if choice.network else 'not required'}", err=True)
            click.echo(f"  Recovery: {choice.rollback}", err=True)
    for number, choice in enumerate(candidate.choices, 1):
        default = " (default)" if choice.default else ""
        click.echo(f"  {number}. {choice.label} [{choice.id}]{default}", err=True)
    default_number = next(
        number for number, choice in enumerate(candidate.choices, 1) if choice.default
    )
    click.echo(f"Choose an option [{default_number}]: ", nl=False, err=True)
    try:
        supplied = sys.stdin.readline()
    except (OSError, ValueError):
        supplied = ""
    answer = supplied.rstrip("\r\n")
    if not answer:
        return candidate.choices[default_number - 1]
    try:
        selected = int(answer)
    except ValueError:
        return candidate.choices[default_number - 1]
    if not 1 <= selected <= len(candidate.choices):
        return candidate.choices[default_number - 1]
    return candidate.choices[selected - 1]


@main.command("diag")
@click.option(
    "-f",
    "--config-file",
    default="zensical.toml",
    show_default=True,
    help="Path to the project's Zensical configuration file.",
)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    help="Show resolved paths, versions and the evidence behind every check.",
)
@click.option(
    "-o",
    "--online",
    is_flag=True,
    help="Also check PyPI and the recorded template revision.",
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    help="Write stable structured output for CI and support requests.",
)
@click.option(
    "-n",
    "--dry-run",
    is_flag=True,
    help="Show every repair option and command that could be used; change nothing.",
)
@click.option(
    "-a",
    "--apply",
    "apply_repairs",
    is_flag=True,
    help="Consider supported repairs, asking [y/N] before every mutation.",
)
@click.option(
    "--fix",
    "legacy_fix",
    is_flag=True,
    hidden=True,
)
@click.option(
    "--apply-check",
    "apply_check",
    multiple=True,
    metavar="CHECK_ID",
    help="Limit a dry run or repair to a stable diagnostic check ID. Repeat as needed.",
)
@click.option(
    "--fix-check",
    "legacy_fix_check",
    multiple=True,
    metavar="CHECK_ID",
    hidden=True,
)
def diag_command(
    config_file: str,
    verbose: bool,
    online: bool,
    json_output: bool,
    dry_run: bool,
    apply_repairs: bool,
    legacy_fix: bool,
    apply_check: tuple[str, ...],
    legacy_fix_check: tuple[str, ...],
) -> None:
    """Diagnose the active environment and project.

    The default run is deterministic and offline. It combines installation,
    configuration, project-integrity, pins, renderer and repository checks in
    one concise report without making changes. ``--dry-run`` shows every
    bounded repair option and command that could be used without choosing or
    executing one. ``--apply`` prints the same complete plan, then asks a
    separate default-No question before each supported mutation. The completed
    repair stages cover transaction-backed metadata, shared files, bounded
    pins, locked project-local renderers, and narrowly lossless TOML fixes.
    Use ``pdk config --check`` when the configuration section needs its full
    resolved-setting report.
    """
    import json

    from prodockit.diagnostics import (
        DIAGNOSTIC_IDS,
        RepairRollbackError,
        RepairTransactionError,
        _content_sha256,
        _sanitise_text,
        build_repair_dry_run,
        inspect,
        repair_adopt_core_assets,
        repair_distribution_metadata,
        repair_mixed_virtual_environment,
        repair_pin_declarations,
        repair_project_configuration,
        repair_shared_file,
    )

    if pathlib.Path(config_file) == pathlib.Path("zensical.toml"):
        _reject_workspace_parent(pathlib.Path.cwd(), purpose="checked")

    fix = apply_repairs or legacy_fix
    fix_check = tuple(dict.fromkeys((*apply_check, *legacy_fix_check)))
    if dry_run and fix:
        raise click.UsageError("--dry-run and --apply are mutually exclusive")
    if fix_check and not (dry_run or fix):
        raise click.UsageError("--apply-check requires --dry-run or --apply")
    unknown_checks = sorted(set(fix_check) - DIAGNOSTIC_IDS)
    if unknown_checks:
        raise click.BadParameter(
            f"unknown diagnostic check ID(s): {', '.join(unknown_checks)}",
            param_hint="--apply-check",
        )
    if fix and not _is_interactive():
        raise click.ClickException(
            "--apply requires an interactive terminal and changed nothing; run "
            "`pdk diag --dry-run --json` to inspect repair alternatives"
        )

    before = inspect(
        config_file,
        online=online,
        retry_reporter=_renderer_retry_warning,
    )
    try:
        repair_plan = build_repair_dry_run(before, check_ids=fix_check) if dry_run or fix else None
    except ValueError as error:
        raise click.BadParameter(str(error), param_hint="--apply-check") from error

    repair_actions: list[dict[str, Any]] = []
    repair_failed = False
    repair_failure_status: str | None = None
    repair_quarantine: str | None = None
    replacement_python: pathlib.Path | None = None
    if fix:
        assert repair_plan is not None
        _render_diagnostic_repair_plan(repair_plan, verbose=verbose, err=json_output, dry_run=False)
        _diagnostic_phase_heading(2, 3, "Decide and repair", err=True)
        eligible_total = sum(
            candidate.status == "available"
            and (
                candidate.id == "installation.metadata.quarantine-stale"
                or candidate.id == "environment.interpreters.rebuild"
                or candidate.id.startswith("dependencies.shared-files.")
                or candidate.id.startswith("dependencies.pins.align-")
                or candidate.id.startswith("renderer.mermaid.install-locked")
                or candidate.id.startswith("renderer.mathjax.install-locked")
                or candidate.id == "renderer.weasyprint.repair-windows-pango"
                or candidate.id.startswith("project.configuration.")
                or candidate.id == "maintenance.adopt-readiness.core-assets"
            )
            for candidate in repair_plan.candidates
        )
        eligible_number = 0
        configuration_fingerprint = next(
            (
                check.data.get("repair_fingerprint")
                for check in before.checks
                if check.id == "project.configuration"
            ),
            None,
        )
        for candidate in repair_plan.candidates:
            base_action: dict[str, Any] = {
                **candidate.as_dict(),
                "selected_choice": None,
                "confirmation": None,
                "changed": [],
                "reason": None,
            }
            if candidate.status == "not-needed":
                base_action["status"] = "not-needed"
                repair_actions.append(base_action)
                continue
            supported = (
                candidate.id == "installation.metadata.quarantine-stale"
                or candidate.id == "environment.interpreters.rebuild"
                or candidate.id.startswith("dependencies.shared-files.")
                or candidate.id.startswith("dependencies.pins.align-")
                or candidate.id.startswith("renderer.mermaid.install-locked")
                or candidate.id.startswith("renderer.mathjax.install-locked")
                or candidate.id == "renderer.weasyprint.repair-windows-pango"
                or candidate.id.startswith("project.configuration.")
                or candidate.id == "maintenance.adopt-readiness.core-assets"
            )
            if candidate.status != "available" or not supported:
                base_action["status"] = "skipped"
                base_action["reason"] = (
                    "This repairer is scheduled for a later delivery stage."
                    if candidate.status == "available"
                    else f"{candidate.disposition}: {candidate.reason}"
                )
                repair_actions.append(base_action)
                continue

            eligible_number += 1
            _diagnostic_stage_heading(
                eligible_number,
                eligible_total,
                f"{candidate.check_id} — {candidate.summary}",
                err=True,
            )
            choice = _choose_diagnostic_repair(candidate)
            base_action["selected_choice"] = choice.id
            if choice.id == "leave-unchanged":
                base_action["status"] = "declined"
                base_action["reason"] = "Leave unchanged was selected."
                repair_actions.append(base_action)
                click.echo(_bootstrap_warning("  DECLINED — left unchanged"), err=True)
                continue
            if choice.id == "review-difference":
                target = choice.affected_paths[0]
                check = next(
                    item for item in before.checks if item.id == "dependencies.shared-files"
                )
                detail = next(
                    item for item in check.data["drifted_files"] if item["path"] == target
                )
                click.echo(f"Review: {target}", err=True)
                click.echo(f"  project SHA-256: {detail['actual_sha256']}", err=True)
                click.echo(f"  installed SHA-256: {detail['expected_sha256']}", err=True)
                base_action["status"] = "selected"
                base_action["reason"] = "Read-only hash comparison shown; nothing changed."
                repair_actions.append(base_action)
                click.echo("  ok — review completed without changes", err=True)
                continue
            click.echo(f"Repair: {candidate.check_id} — {choice.label}", err=True)
            if choice.affected_paths:
                click.echo(f"Scope: {', '.join(choice.affected_paths)}", err=True)
            if candidate.check_id == "environment.interpreters":
                click.echo(
                    "Recovery: the complete prior .venv remains in the diagnostic quarantine",
                    err=True,
                )
            elif candidate.check_id == "renderer.weasyprint":
                click.echo(
                    "Recovery: pacman's package cache and the prior user environment values",
                    err=True,
                )
            else:
                boundary = (
                    "active environment"
                    if candidate.check_id == "installation.metadata"
                    else "project root"
                )
                click.echo(
                    f"Backup: {boundary}/.prodockit-quarantine/diagnostics/<UTC timestamp>",
                    err=True,
                )
            verification = {
                "environment.interpreters": (
                    "a fresh replacement Python imports the required packages and owns pdk; "
                    "diagnostics continue in that fresh process"
                ),
                "installation.metadata": "distribution discovery is readable and unique",
                "dependencies.shared-files": "the selected file matches the installed bytes",
                "dependencies.pins": "all selected package declarations use the chosen version",
                "renderer.mermaid": "the Python Mermaid runtime passes its preflight",
                "renderer.mathjax": (
                    "MathJax renders a health-check expression and website assets exist"
                ),
                "renderer.weasyprint": (
                    "the architecture-matched DLL and package pass, the environment is active, "
                    "and a fresh Python imports WeasyPrint"
                ),
                "project.configuration": "the edited TOML parses and the selected problem is gone",
                "maintenance.adopt-readiness": (
                    "the standard extensions, stylesheets, JavaScript files, and "
                    "configuration hierarchy pass Adopt assessment"
                ),
            }[candidate.check_id]
            click.echo(f"Verify: {verification}", err=True)
            if choice.warning:
                click.echo(_bootstrap_warning(f"WARNING: {choice.warning}"), err=True)
                click.echo(f"Recovery: {choice.rollback}", err=True)
                click.echo(f"Network: {'required' if choice.network else 'not required'}", err=True)
            confirmed, supplied = _strict_diagnostic_confirmation()
            base_action["confirmation"] = supplied
            if not confirmed:
                base_action["status"] = "declined"
                base_action["reason"] = "Only the exact answer y confirms this repair."
                repair_actions.append(base_action)
                continue
            try:
                project_root = pathlib.Path(config_file).resolve().parent
                result_status: str
                action_manifest: str | None
                action_quarantine: str | None
                if candidate.check_id == "environment.interpreters":
                    interpreter_check = next(
                        check for check in before.checks if check.id == "environment.interpreters"
                    )
                    selected_key = (
                        "project" if choice.id == "rebuild-with-project-python" else "shell"
                    )
                    selected_data = interpreter_check.data["repair_interpreters"][selected_key]
                    environment_repair = repair_mixed_virtual_environment(
                        project_root,
                        base_executable=selected_data["base_executable"],
                        expected_fingerprint=interpreter_check.data["repair_fingerprint"],
                        retry_reporter=_renderer_retry_warning,
                    )
                    result_status = environment_repair.status
                    changed = environment_repair.changed
                    action_manifest = environment_repair.manifest
                    action_quarantine = environment_repair.quarantine
                    replacement_python = project_root / ".venv" / "bin" / "python"
                elif candidate.check_id == "installation.metadata":
                    metadata_check = next(
                        check for check in before.checks if check.id == "installation.metadata"
                    )
                    metadata_repair = repair_distribution_metadata(
                        project_root,
                        expected_fingerprint=metadata_check.data.get("repair_fingerprint"),
                    )
                    result_status = metadata_repair.status
                    changed = metadata_repair.moved
                    action_manifest = metadata_repair.manifest
                    action_quarantine = metadata_repair.quarantine
                elif candidate.check_id == "dependencies.shared-files":
                    target = choice.affected_paths[0]
                    shared_check = next(
                        check for check in before.checks if check.id == "dependencies.shared-files"
                    )
                    shared_data = next(
                        item
                        for item in shared_check.data["drifted_files"]
                        if item["path"] == target
                    )
                    shared_repair = repair_shared_file(
                        project_root,
                        target,
                        expected_status=shared_data["status"],
                        expected_actual_sha256=shared_data["actual_sha256"],
                        expected_sha256=shared_data["expected_sha256"],
                    )
                    result_status = shared_repair.status
                    changed = shared_repair.changed
                    action_manifest = shared_repair.manifest
                    action_quarantine = shared_repair.quarantine
                elif candidate.check_id == "dependencies.pins":
                    assert choice.command_argv is not None
                    package, version = choice.command_argv[-1].split("=", 1)
                    pins_check = next(
                        check for check in before.checks if check.id == "dependencies.pins"
                    )
                    package_data = next(
                        item for item in pins_check.data["packages"] if item["package"] == package
                    )
                    pin_repair = repair_pin_declarations(
                        project_root,
                        package,
                        version,
                        expected_fingerprint=package_data["fingerprint"],
                    )
                    result_status = pin_repair.status
                    changed = pin_repair.changed
                    action_manifest = pin_repair.manifest
                    action_quarantine = pin_repair.quarantine
                elif candidate.check_id == "maintenance.adopt-readiness":
                    adopt_check = next(
                        check
                        for check in before.checks
                        if check.id == "maintenance.adopt-readiness"
                    )
                    adopt_repair = repair_adopt_core_assets(
                        project_root,
                        options=adopt_check.data["options"],
                        expected_fingerprint=adopt_check.data["core_fingerprint"],
                    )
                    result_status = adopt_repair.status
                    changed = adopt_repair.changed
                    action_manifest = adopt_repair.manifest
                    action_quarantine = adopt_repair.quarantine
                else:
                    configuration_check = next(
                        check for check in before.checks if check.id == "project.configuration"
                    )
                    problem = next(
                        item
                        for item in configuration_check.data["repairable_problems"]
                        if item["id"] == choice.id
                    )
                    assert configuration_fingerprint is not None
                    configuration_repair = repair_project_configuration(
                        project_root,
                        problem,
                        expected_fingerprint=configuration_fingerprint,
                    )
                    result_status = configuration_repair.status
                    changed = configuration_repair.changed
                    action_manifest = configuration_repair.manifest
                    action_quarantine = configuration_repair.quarantine
                    configuration_fingerprint = _content_sha256(project_root / "zensical.toml")
            except RepairTransactionError as error:
                base_action["status"] = (
                    "rolled-back"
                    if isinstance(error, RepairRollbackError) or "rolled back" in str(error)
                    else "refused"
                )
                base_action["reason"] = _sanitise_text(
                    str(error), pathlib.Path(config_file).resolve().parent
                )
                repair_actions.append(base_action)
                repair_failed = True
                repair_failure_status = base_action["status"]
                click.echo(_bootstrap_error(f"  FAILED — {base_action['reason']}"), err=True)
                break
            base_action["status"] = (
                "applied" if result_status in {"repaired", "applied"} else "not-needed"
            )
            base_action["changed"] = list(changed)
            base_action["manifest"] = action_manifest
            repair_quarantine = action_quarantine
            repair_actions.append(base_action)
            click.echo("  ok — applied and verified", err=True)
            if replacement_python is not None:
                break

    if replacement_python is not None:
        click.echo(
            "The environment was rebuilt. Continuing verification with its fresh Python process.",
            err=True,
        )
        command = [
            str(replacement_python),
            "-m",
            "prodockit",
            "diag",
            "--config-file",
            config_file,
        ]
        if verbose:
            command.append("--verbose")
        if online:
            command.append("--online")
        if json_output:
            command.append("--json")
        completed = subprocess.run(command, cwd=pathlib.Path(config_file).resolve().parent)
        raise click.exceptions.Exit(completed.returncode)

    report = (
        inspect(
            config_file,
            online=online,
            retry_reporter=_renderer_retry_warning,
        )
        if fix
        else before
    )
    if fix:
        _diagnostic_phase_heading(3, 3, "Verify final state", err=json_output)
    if json_output:
        if fix:
            payload = {
                "schema_version": 2,
                "before": before.as_dict(),
                "repair": {
                    "requested": True,
                    "online": online,
                    "status": (
                        repair_failure_status
                        if repair_failed
                        else (
                            "repaired"
                            if any(item["status"] == "applied" for item in repair_actions)
                            else "declined"
                        )
                    ),
                    "quarantine": repair_quarantine,
                    "actions": repair_actions,
                },
                "after": report.as_dict(),
            }
        else:
            payload = report.as_dict()
            if repair_plan is not None:
                payload["dry_run"] = repair_plan.as_dict()
        click.echo(json.dumps(payload, indent=2, sort_keys=True))
    else:
        if dry_run and repair_plan is not None:
            _render_diagnostic_repair_plan(repair_plan, verbose=verbose, err=False, dry_run=True)
        if fix:
            applied = [item for item in repair_actions if item["status"] == "applied"]
            declined = [item for item in repair_actions if item["status"] == "declined"]
            click.echo(f"Repair result: {len(applied)} applied, {len(declined)} declined")
            if repair_quarantine:
                click.echo(f"Recovery manifest: {repair_quarantine}/manifest.json")
        click.echo("Prodockit diagnostics")
        click.echo(f"  Project: {report.project_root}")
        click.echo(f"  Config:  {report.config_file}")
        click.echo(f"  Mode:    {'online' if online else 'offline'}")
        section = ""
        labels = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}
        colours = {"pass": None, "warn": _WARNING_COLOUR, "fail": "bright_magenta"}
        for check in report.checks:
            if check.section != section:
                section = check.section
                click.echo(f"\n{section}")
            label = click.style(
                labels[check.status],
                fg=colours[check.status],
                bold=check.status != "pass",
            )
            click.echo(f"  {label} {check.summary}")
            if verbose or check.status != "pass":
                for detail in check.details:
                    click.echo(f"       {detail}")

        counts = report.counts
        click.echo(
            f"\nResult: {report.status.upper()} "
            f"({counts['pass']} passed, {counts['warn']} warnings, {counts['fail']} failures)"
        )
        if report.status == "fail":
            click.echo("Fix the failures above, then run `pdk diag` again.")
        elif report.status == "warn":
            click.echo("Required checks passed; review the warnings above.")
        else:
            click.echo("Every required diagnostic check passed.")
        publishing_attention = any(
            check.id.startswith("publishing.") and check.status != "pass" for check in report.checks
        )
        if publishing_attention:
            local_attention = any(
                not check.id.startswith("publishing.")
                and check.id != "repository.git"
                and check.status != "pass"
                for check in report.checks
            )
            if not local_attention:
                click.echo("Local prerequisites passed; run the local build to verify the site.")
            click.echo(
                "Publishing preparation needs attention; follow the correction routes above. "
                "Publishing warnings alone do not block local testing."
            )

    if report.status == "fail" or repair_failed:
        raise click.exceptions.Exit(1)


@main.command("shared-files")
@click.option(
    "-r",
    "--root",
    default=".",
    show_default=True,
    help="Project root containing .prodockit-shared-files.toml.",
)
@click.option(
    "--check",
    is_flag=True,
    help="Exit non-zero if a managed file is missing or differs.",
)
@click.option(
    "-a",
    "--apply",
    "apply_changes",
    is_flag=True,
    help="Replace missing or different files.",
)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    help="Also show expected and actual SHA-256 hashes.",
)
def shared_files(root: str, check: bool, apply_changes: bool, verbose: bool) -> None:
    """Check or restore files shared by the prodockit documentation sites.

    The installed prodockit release supplies the canonical content. A
    repository opts in through `.prodockit-shared-files.toml`; no sibling
    checkout or network request is used.
    """

    from prodockit.shared_files import SharedFileError, apply, drift, inspect

    if check and apply_changes:
        raise click.UsageError("--check and --apply cannot be used together")
    try:
        states = inspect(root)
    except SharedFileError as error:
        raise click.ClickException(str(error)) from error

    if not states:
        click.echo("No shared-file manifest found. Nothing to check.")
        return

    _shared_file_report(states, verbose=verbose)
    problems = drift(states)
    if check:
        if problems:
            click.echo("\nShared-file drift detected.", err=True)
            click.echo("Run `prodockit shared-files --apply`, review the changes, and commit them.")
            raise click.exceptions.Exit(1)
        click.echo("\nEvery managed shared file matches the installed prodockit release.")
        return

    if not apply_changes:
        if problems:
            click.echo("\nNo changes made.")
            click.echo("Run `prodockit shared-files --apply` to replace the files shown above.")
        else:
            click.echo("\nEvery managed shared file is already current.")
        return

    try:
        changed = apply(root, states)
    except SharedFileError as error:
        raise click.ClickException(str(error)) from error
    if not changed:
        click.echo("\nEvery managed shared file is already current. No changes made.")
        return
    click.echo("\nUpdated:")
    for path in changed:
        click.echo(f"  {path}")
    click.echo("\nReview the local changes before committing them.")


@main.command()
@click.version_option(
    __version__,
    "--version",
    message="prodockit bootstrap, version %(version)s",
)
@click.option(
    "--check",
    "check_only",
    is_flag=True,
    help="Report each activity's state and change nothing.",
)
@click.option(
    "-n",
    "--dry-run",
    is_flag=True,
    help="Print the exact commands a real run would use, without running them.",
)
@click.option(
    "-a",
    "--apply",
    "apply_stages",
    is_flag=True,
    help="Actually set up the activities that need it, asking before each one.",
)
@click.option(
    "--configure",
    is_flag=True,
    help="Answer the configuration questions again, then stop.",
)
@click.option(
    "--config",
    "config_file",
    default=None,
    help=(
        ".pdkboot.toml in the current or nearest parent directory is the default. "
        "Pass another bootstrap config path explicitly."
    ),
)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    help="Report each setup operation before it starts, including checks that may take time.",
)
def bootstrap(
    check_only: bool,
    dry_run: bool,
    apply_stages: bool,
    configure: bool,
    config_file: str | None,
    verbose: bool,
) -> None:
    """Set up this machine and a project based on prodockit-template.

    Checks all 20 activities - prodockit's own environment, editor, git, SSH
    key/config/agent/upload, clone, history, remote, commit identity, the
    project's own environment and the rest - and reports
    which are already done. Rerunnable: an activity that is set up correctly
    is left alone.

    This is specifically for projects based on prodockit-template, not a
    general Zensical installer. This cannot be the first thing you run: it
    is a prodockit command, so
    Python and `pip install prodockit` necessarily come first.

    With no options this reports what it finds and changes nothing - the
    safe default, and the question most people are actually asking. Phase
    1 installs nothing either way.
    """
    modes = {
        "--check": check_only,
        "--dry-run": dry_run,
        "--apply": apply_stages,
        "--configure": configure,
    }
    selected = [name for name, enabled in modes.items() if enabled]
    if len(selected) > 1:
        raise click.UsageError(f"Choose only one operating mode; got {', '.join(selected)}.")

    # Bare `prodockit bootstrap` is a checking run. Defaulting to the
    # read-only behaviour matters more than usual here: the alternative
    # default is a command that starts installing software because someone
    # typed it to see what it did.
    if not dry_run and not apply_stages and not configure:
        check_only = True

    def progress(message: str) -> None:
        if verbose:
            click.echo(f"[boot] {message}", err=True)

    progress("locating configuration")
    path = Path(config_file) if config_file else bootstrap_local_config_path()
    progress("loading configuration")
    try:
        config = load_bootstrap_config(path)
    except BootstrapConfigError as error:
        click.echo(f"Error: {error}", err=True)
        sys.exit(1)

    # Asked for explicitly, or because applying without the answers would
    # clone into a directory named after nothing.
    if configure or (apply_stages and not config.is_complete):
        progress("collecting configuration answers")
        config = _ask_for_configuration(config)
        save_bootstrap_config(path, config)
        click.echo(f"\nSaved to {path}")
        if keep_out_of_git(path):
            click.echo(f"Added {path.name} to .gitignore - it holds your own details.")
        if configure:
            return

    # Offer to fill anything still blank before checking, so the run that
    # follows can actually judge the project stages rather than reporting
    # three unknowns and leaving the reader to work out what to do.
    progress("checking configuration answers")
    config, answered_in_full = _offer_to_fill_gaps(config, path)
    if answered_in_full:
        # Stopping where `--configure` stops, and for the same reason: the
        # run has just told the reader the namespace and repository name
        # to note down, and a stage report would scroll both away (#433).
        click.echo("Run `prodockit bootstrap` to see what is set up.")
        return

    try:
        progress("preparing host checks")
        # The guided profile affects how the command runner itself is constructed,
        # not only how reports are presented. On Windows the
        # runner must give Git the built-in OpenSSH executable connected to
        # Windows' ssh-agent. Setting ``context.guided`` afterwards left
        # the already-built runner using a different SSH client: ``ssh -T`` authenticated,
        # while ``git ls-remote`` immediately reported ``Permission denied``.
        context = build_bootstrap_context(config, guided=True)
    except UnsupportedHostError as error:
        click.echo(f"Error: {error}", err=True)
        sys.exit(1)

    stages = STAGES
    def stage_progress(action: str, stage: Stage, number: int, total: int) -> None:
        progress(f"activity {number}/{total}: {action} {stage.summary}")

    if check_only:
        reports = (
            check_all(context, stages, progress=stage_progress)
            if verbose
            else check_all(context, stages)
        )
    else:
        reports = (
            plan_all(context, stages, progress=stage_progress)
            if verbose
            else plan_all(context, stages)
        )
    progress("activity checks complete")

    if apply_stages:
        _apply_outstanding(context, reports, path)
        return

    symbols = {
        Status.OK: "ok  ",
        Status.WARNING: "WARN",
        Status.MISSING: "MISS",
        Status.WRONG: "WRONG",
        Status.UNKNOWN: "?   ",
        Status.BLOCKED: "WAIT",
    }
    for number, report in enumerate(reports, start=1):
        symbol = symbols[report.result.status]
        waiting = context.guided and _bootstrap_waiting(report)
        if waiting:
            symbol = "WAIT"
        detail = f" - {report.result.detail}" if report.result.detail else ""
        line = f"{number:2}  {symbol}  {report.stage.summary}{detail}"
        click.echo(_bootstrap_status(line, report.result.status) if context.guided else line)
        if dry_run and report.plan is not None and not waiting:
            # In the order they actually happen: prepare, run, finish.
            for instruction in report.plan.instructions:
                _echo_wrapped_instruction(instruction)
            if report.plan.cwd:
                click.echo(f"        in:  {report.plan.cwd}")
            for command in report.plan.commands:
                _echo_dry_run_command(command)
            for instruction in report.plan.follow_up:
                _echo_wrapped_instruction(instruction)

    outstanding = [r for r in reports if r.needs_work]
    click.echo()
    _report_contacts(context)
    if not outstanding:
        click.echo(f"All {len(reports)} activities are set up.")
        return
    click.echo(f"{len(outstanding)} of {len(reports)} activities need work.")
    if check_only:
        # Both halves, because only one was ever offered. A reader who has
        # just been told fourteen stages need work is being shown how to
        # look, and not how to act - and `--apply` is the one they came
        # for (prodockit-extensions#376).
        click.echo(
            "Run with --dry-run to see how the configuration will be applied, "
            "or with --apply to apply it."
        )
    elif dry_run:
        # The same gap at the other end: a reader who has just read the
        # commands is the one most ready to run them, and nothing said how
        # (#376).
        click.echo("Run with --apply to work through these, asking before each one.")
    # Non-zero so this is usable as a check in a script, matching
    # `sync-repo --check` and `pins --check`.
    sys.exit(1)


def _report_pdf_project_files(config_file: str) -> None:
    root = Path(config_file).resolve().parent
    for path in prepare_project_files(config_file):
        click.echo(f"  Updated PDF project file: {path.relative_to(root)}")


def _run_pdf_command(
    config_file: str,
    markdown_file: str | None,
    *,
    portable: Prepared | None = None,
    publish_portable: bool = False,
) -> None:
    """Run the supported built-site PDF renderer with CLI presentation."""
    if markdown_file:
        click.echo(f"Building PDF from {config_file} using {markdown_file}...")
    else:
        click.echo(f"Building PDF from {config_file}...")
    if Path(config_file).is_file():
        from prodockit.zensical_macros import find_legacy_macro_calls

        try:
            project = load_project_config(config_file)
        except (OSError, ValueError):
            pass  # The PDF renderer reports invalid configuration below.
        else:
            include_dirs = []
            macros = project.markdown_extensions.get("zensical.extensions.macros", {})
            configured_include = macros.get("include_dir")
            if isinstance(configured_include, str) and configured_include:
                include_dir = (project.root / configured_include).resolve()
                if include_dir.is_relative_to(project.root):
                    include_dirs.append(include_dir)
            old_calls = find_legacy_macro_calls(project.docs_dir, include_dirs)
            if old_calls:
                click.echo("Warning: legacy Prodockit macros in Markdown:", err=True)
                for name in (
                    "heading_counter_reset",
                    "reference_style",
                    "acronym_style",
                    "glossary_style",
                ):
                    click.echo(f"  {name}() -> pdk_{name}()", err=True)
                for path, name in sorted(set(old_calls)):
                    relative = (
                        path.relative_to(project.docs_dir)
                        if path.is_relative_to(project.docs_dir)
                        else path.relative_to(project.root)
                    )
                    click.echo(
                        f"  found {name}() in {relative}",
                        err=True,
                    )
    built_site = None
    try:
        built_site = (
            portable.site if portable is not None else load_project_config(config_file).site_dir
        )
        try:
            built_site_label = built_site.relative_to(Path.cwd())
        except ValueError:
            built_site_label = built_site
        click.echo(f"Using the completed Zensical build in {built_site_label}")
    except (OSError, ValueError):
        # The renderer reports the configuration error consistently with
        # all other public PDF failures below.
        pass

    def say(number: int, total: int, title: str) -> None:
        # A PDF build is minutes of silence otherwise, and a silent
        # terminal is indistinguishable from a hung one - the same
        # reasoning as the install output in `bootstrap --apply`
        # (prodockit-extensions#375).
        click.echo(f"  [{number}/{total}] {title}")

    started = time.monotonic()
    try:
        if portable is None:
            if built_site is not None:
                reject_portable_site(built_site)
            if Path(config_file).is_file():
                _report_pdf_project_files(config_file)
            output_path = build_pdf_from_built_site(
                config_file, markdown_file=markdown_file, on_stage=say
            )
        else:
            from prodockit.portable.project import render_portable_pdf

            output_path = render_portable_pdf(
                config_file, portable, markdown_file=markdown_file, on_stage=say,
                publish=publish_portable,
            )
    except (
        BuiltSiteError,
        PdfBuildError,
        RevisionDateError,
        SourceBundleError,
        MermaidBackendUnavailableError,
        MermaidRenderError,
        PdfPythonRequirementsError,
        PdfProjectFilesError,
        RuntimeProviderUnavailableError,
        RuntimeStoreError,
        ValueError,
        OSError,
    ) as error:
        click.echo(f"Error: {error}", err=True)
        _echo_captured_stderr(error)
        sys.exit(1)
    click.echo(f"Wrote {output_path} in {_took(time.monotonic() - started)}")


def _pdf_options(command: Callable[_P, _R]) -> Callable[_P, _R]:
    """Apply the PDF command's shared input options."""
    command = click.option(
        "-m",
        "--markdown-file",
        default=None,
        help=(
            "Include only this Markdown file in the PDF (relative to docs_dir), "
            "ignoring nav for the PDF contents. The public pdf command reads "
            "that page from the completed site; CONFIG_FILE supplies everything else."
        ),
    )(command)
    return click.option(
        "-f",
        "--config-file",
        default="zensical.toml",
        show_default=True,
        help="Path to your project's Zensical config file.",
    )(command)


def _windows_arm64_local_pdf_error() -> str | None:
    environment = current_runtime_environment()
    if environment.system != "windows" or environment.architecture not in {
        "arm64",
        "aarch64",
    }:
        return None
    return (
        "Local PDF generation is not supported on Windows ARM64. Build and serve "
        "the website locally, then use the GitLab pipeline on a supported runner "
        "to generate the rendered document and source-bundle PDFs."
    )


@main.command()
@click.option(
    "--prepare",
    "prepare_components",
    multiple=True,
    type=click.Choice([*COMPONENTS, "all"], case_sensitive=False),
    help=(
        "Validate and prepare a project-local PDF component, then exit without "
        "building a PDF. Repeat the option or use 'all'."
    ),
)
@_pdf_options
@click.option(
    "--manifest",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Select a completed portable build for pdk -p pdf.",
)
def pdf(
    config_file: str,
    markdown_file: str | None,
    prepare_components: tuple[str, ...],
    manifest: Path | None,
) -> None:
    """Check built website markup and maths, then build a PDF from the
    completed Zensical site. CONFIG_FILE supplies nav, docs directory, fonts,
    page size, and other PDF settings."""
    ctx = click.get_current_context()
    portable = bool(ctx.find_root().obj.get("portable"))
    if portable and (manifest is None or prepare_components):
        raise click.UsageError("use pdk -p pdf --manifest MANIFEST without --prepare")
    if manifest is not None and not portable:
        raise click.UsageError("--manifest requires pdk --portable (or pdk -p)")
    if prepare_components:
        try:
            requested = {component.lower() for component in prepare_components}
            unsupported = _windows_arm64_local_pdf_error()
            if unsupported and not requested.issubset({"pandoc"}):
                raise click.ClickException(unsupported)
            if not unsupported and Path(config_file).is_file():
                _report_pdf_project_files(config_file)
            python_prepared = None
            include_index = False
            if "all" in requested:
                project_config = load_project_config(config_file)
                include_index = resolve_index_settings(
                    project_config.markdown_extensions.get("prodockit.index")
                ).include
            standalone = sys.platform == "win32" or standalone_weasyprint_available()
            if not standalone and requested.intersection({"weasyprint", "all"}):
                python_prepared = (
                    prepare_pdf_python_requirements(config_file, include_index=include_index)
                    if "all" in requested
                    else prepare_pdf_python_requirements(config_file)
                )
            elif include_index:
                if sys.platform == "win32":
                    python_prepared = prepare_pdf_python_requirements(
                        config_file, include_index=True
                    )
                else:
                    python_prepared = prepare_pdf_python_requirements(
                        config_file, include_index=True, standalone_renderer=True
                    )
            runtime_request = tuple(
                component for component in prepare_components
                if standalone or component.lower() != "weasyprint"
            )
            prepared = prepare_runtime_components(config_file, runtime_request)
        except (
            PdfRuntimeConfigError,
            PdfPythonRequirementsError,
            PdfProjectFilesError,
            ProjectConfigError,
            RuntimeProviderUnavailableError,
            RuntimeStoreError,
            SettingError,
            OSError,
        ) as error:
            raise click.ClickException(str(error)) from error
        if python_prepared is not None:
            state = "Already prepared" if python_prepared.cached else "Prepared"
            click.echo(
                f"{state} PDF Python requirements ({python_prepared.version}) "
                f"in {python_prepared.path}"
            )
        for result in prepared:
            state = "Already prepared" if result.cached else "Prepared"
            click.echo(f"{state} {result.component} {result.version} in {result.path}")
        return
    if unsupported := _windows_arm64_local_pdf_error():
        raise click.ClickException(unsupported)
    try:
        default_portable = configured_portable(ctx, config_file)
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    if manifest is not None or default_portable:
        from prodockit.portable.project import portable_pdf_generation

        selected_config = (
            config_file
            if default_portable or ctx.get_parameter_source("config_file")
            is not click.core.ParameterSource.DEFAULT
            else None
        )
        try:
            with portable_pdf_generation(manifest, selected_config, markdown_file) as (
                original, generation
            ):
                check_pdf_environment(original)
                _run_pdf_command(
                    str(original), markdown_file, portable=generation,
                    publish_portable=default_portable,
                )
        except (OSError, ValueError, RuntimeError) as error:
            raise click.ClickException(str(error)) from error
        return
    try:
        check_pdf_environment(config_file)
    except BuildEnvironmentError as error:
        raise click.ClickException(str(error)) from error
    _run_pdf_command(config_file, markdown_file)


@main.command("update-dates")
@click.option(
    "-f",
    "--config-file",
    default="zensical.toml",
    show_default=True,
    help="Path to the project's Zensical configuration file.",
)
@click.option(
    "--modification-dates",
    is_flag=True,
    help="Use source-file modification dates instead of Git author dates.",
)
def update_dates(config_file: str, modification_dates: bool) -> None:
    """Add per-page update dates to an already-built website.

    This works in an existing Zensical project without adopting
    Prodockit's extensions, styles, template, or publishing setup.
    Git supplies the last-update date when full history is available. A
    non-Git project or untracked page uses the source file's modification
    date. Run Zensical first; this command changes only generated
    HTML and never invokes the site builder or edits source files.
    """
    click.echo(f"Updating dates in the site built from {config_file}...")
    try:
        result = update_built_site_revision_dates(
            config_file,
            use_modification_dates=modification_dates,
        )
    except (ProjectConfigError, RevisionDateError, OSError) as error:
        click.echo(f"Error: {error}", err=True)
        _echo_captured_stderr(error)
        sys.exit(1)

    counts = {
        source: sum(page.updated_source == source for page in result.pages)
        for source in ("git", "mtime", "manual", "existing")
    }
    click.echo(
        "Revision dates: "
        f"{counts['git']} from Git · "
        f"{counts['mtime']} from file modification times · "
        f"{counts['manual']} manually set · "
        f"{counts['existing']} already present in built HTML"
    )
    for page in result.pages:
        if page.updated_source == "mtime":
            click.echo(f"  Note: {page.source_path} uses its file modification time")
    click.echo(f"Updated {result.site_dir}")


@main.command("source-bundle")
@click.option(
    "-f",
    "--config-file",
    default="zensical.toml",
    show_default=True,
    help="Path to your project's Zensical config file.",
)
def source_bundle(config_file: str) -> None:
    """Bundle your project's Markdown content and CONFIG_FILE into a
    separate PDF - one file per page - for a submission that needs the
    underlying source alongside the rendered document.

    A separate command from `prodockit pdf`, so a project that wants only
    one of the two PDFs doesn't pay for the other. See the PDF generation
    docs for what gets included and how to change it.
    """
    if unsupported := _windows_arm64_local_pdf_error():
        raise click.ClickException(unsupported)
    click.echo(f"Building source bundle from {config_file}...")
    try:
        output_path = build_source_bundle_from_zensical_config(config_file)
    except (
        RuntimeProviderUnavailableError,
        RuntimeStoreError,
        PdfPythonRequirementsError,
        SourceBundleError,
        ValueError,
        OSError,
    ) as error:
        click.echo(f"Error: {error}", err=True)
        _echo_captured_stderr(error)
        sys.exit(1)
    click.echo(f"Wrote {output_path}")


@main.command("sync-repo")
@click.option(
    "-f",
    "--config-file",
    default="zensical.toml",
    show_default=True,
    help="Path to your project's Zensical config file.",
)
@click.option(
    "--readme",
    "readme_path",
    default="README.md",
    show_default=True,
    help="README to update the repo-badges block in. Pass an empty value to skip it.",
)
@click.option(
    "--remote",
    default="origin",
    show_default=True,
    help="Which git remote to read the repository URL from.",
)
@click.option(
    "--branch",
    "default_branch",
    default=None,
    help=(
        "Default branch to build edit_uri and GitLab build-badge links "
        "from. Detected from the remote when not given."
    ),
)
@click.option(
    "--check",
    is_flag=True,
    help=(
        "Report what would change and exit non-zero if anything would, "
        "without writing. For CI, to catch a config that has drifted from "
        "the remote it is served from."
    ),
)
@click.option("--site-name", default=None, help="Set the website title.")
@click.option("--site-url", "site_address", default=None, help="Set the published website address.")
@click.option("--create-readme", is_flag=True, help="Create a minimal README if it is missing.")
def sync_repo(
    config_file: str,
    readme_path: str,
    remote: str,
    default_branch: str | None,
    check: bool,
    site_name: str | None,
    site_address: str | None,
    create_readme: bool,
) -> None:
    """Match your repo links, brand icon and README badges to the git
    remote this checkout actually uses.

    Updates `repo_url`, `repo_name`, `theme.icon.repo` and `edit_uri` in
    CONFIG_FILE, and the badge row between the `repo-badges` markers in
    your README if those markers are present. Run it after changing a
    remote, or as a build step before `zensical build`.
    """

    def configure(repo_url: str, name: str, address: str) -> tuple[str, str | None]:
        click.secho("Complete your website details", fg="cyan", bold=True)
        click.echo(f"Repository from {remote}: {repo_url}")
        click.confirm("Use this repository?", default=True, abort=True)
        title = click.prompt("Website title", default=name).strip()
        click.secho(
            "The suggested Pages address is not proof that the website is published.",
            fg="yellow",
        )
        if not click.confirm("Configure the website address now?", default=True):
            return title, None
        url = click.prompt(
            "Website address (leave blank if not known)", default=address, show_default=True
        ).strip()
        return title, url or None

    try:
        result = sync_repo_metadata(
            config_file,
            readme_path=readme_path or None,
            remote=remote,
            default_branch=default_branch,
            check=check,
            site_name=site_name,
            site_address=site_address,
            create_readme=create_readme,
            configure=configure if sys.stdin.isatty() and not check else None,
        )
    except SyncRepoError as error:
        click.echo(f"Error: {error}", err=True)
        sys.exit(1)

    for note in result.notes:
        click.echo(f"Note: {note}")

    if not result.changed:
        click.echo(f"Already in sync with the {result.label} remote ({result.repo_url})")
        return

    changed = ", ".join(result.changes)
    if check:
        click.echo(
            f"Out of sync with the {result.label} remote ({result.repo_url}); "
            f"would update: {changed}",
            err=True,
        )
        sys.exit(1)
    click.echo(f"Detected {result.label} remote ({result.repo_url}); updated: {changed}")



_ADOPT_PHASES = (
    "Assess",
    "Integrate",
    "Optional renderers",
    "Verify",
    "Site and repository details",
)


def _adopt_correction_summary(checks: Sequence[Any]) -> None:
    groups: dict[str, list[str]] = {}
    for check in checks:
        if check.status == "pass":
            continue
        if check.status == "warn" and getattr(check, "data", {}).get("deferred"):
            command = "deferred"
        elif check.id in {"publishing.details", "repository.git", "maintenance.adopt-readiness"}:
            command = "pdk adopt --apply"
        elif check.id in {"dependencies.pins", "dependencies.shared-files"}:
            command = "pdk diag --apply"
        else:
            command = ""
        groups.setdefault(command, []).append(check.summary)
    for command, problems in groups.items():
        if command == "deferred":
            heading = "Deferred until first PDF use (no Adopt action needed):"
        elif command:
            heading = f"Run '{command}' to correct:"
        else:
            heading = "Other actions needed (see details above):"
        click.secho(heading, fg="yellow", bold=True)
        for number, problem in enumerate(problems, 1):
            click.echo(f"{number}. {problem}")


def _adopt_finish_details(root: Path, *, apply: bool, offline: bool) -> None:
    from prodockit.adopt_identity import configure
    from prodockit.adopt_repository import activity_heading, setup
    from prodockit.project_config import find_project_config

    path = find_project_config(root)
    if path is None:
        return
    if apply:
        proposals = [
            (source, destination)
            for source, destination in (
                ("pdk.yml", ".github/workflows/docs.yml"),
                (".gitlab-pdk.yml", ".gitlab-ci.yml"),
            )
            if (root / source).is_file()
        ]
        if proposals:
            click.echo(_bootstrap_warning("BUILD AUTOMATION — MANUAL REVIEW NEEDED"))
            click.echo(
                "Your existing build files were preserved. Review and merge these proposals:"
            )
            for source, destination in proposals:
                click.echo(f"  ./{source} → ./{destination}")
            click.echo("The proposal files do not run automatically. Local testing can continue.")
    _adopt_phase_heading(5, _ADOPT_PHASES[-1])
    interactive = sys.stdin.isatty()
    if apply and interactive:
        click.secho("OPTIONAL — Git and repository setup", fg=(230, 159, 0), bold=True)
        click.echo(
            "You can keep testing locally without a hosted repository. "
            "If you choose Yes, each change still needs your approval."
        )
        click.echo("No commits, uploads or Pages publishing will be performed.")
    repository_setup = bool(
        apply
        and interactive
        and click.confirm(
            "Would you like to set up a GitHub or GitLab repository for this site?", default=False
        )
    )
    activity_heading(
        "Site details",
        "Check the site title and addresses in zensical.toml; ask only for missing details.",
    )
    configure(
        path,
        apply=apply,
        interactive=interactive,
        repository_setup=repository_setup if apply and interactive else True,
    )
    if apply and interactive:
        if repository_setup:
            try:
                setup(path, offline=offline)
            except (OSError, subprocess.SubprocessError):
                click.secho(
                    "Repository setup could not finish. Check the host and local repository "
                    "before retrying; no automatic retry or push was attempted.",
                    fg="yellow",
                )
        activity_heading(
            "Check the completed setup",
            "Look for common errors and show how to correct anything still outstanding.",
        )
        if click.confirm("Run diagnostics now to check the completed setup?", default=True):
            from prodockit.diagnostics import inspect

            report = inspect(path, online=False)
            for check in report.checks:
                if check.status != "pass":
                    click.secho(
                        f"{check.status.upper()}: {check.summary}",
                        fg="red" if check.status == "fail" else "yellow",
                    )
                    for detail in check.details:
                        click.echo(f"  {detail}")
            if report.status == "pass":
                click.secho(
                    "Diagnostics passed. The local setup is ready for build testing.", fg="green"
                )
            else:
                if any(check.status == "fail" for check in report.checks):
                    click.secho(
                        "Adoption completed, but required setup prerequisites remain.",
                        fg="yellow",
                    )
                else:
                    click.secho(
                        "Adoption completed. Review deferred or optional items before the "
                        "relevant build or publishing step.",
                        fg="yellow",
                    )
                _adopt_correction_summary(report.checks)


def _adopt_phase_heading(number: int, name: str) -> None:
    click.echo("")
    click.echo(click.style("═" * 78, bold=True, fg="bright_blue"))
    click.echo(
        click.style(
            f"Phase {number}/{len(_ADOPT_PHASES)} — {name}",
            bold=True,
            fg="bright_blue",
        )
    )
    click.echo(click.style("═" * 78, bold=True, fg="bright_blue"))


def _adopt_stage_heading(number: int, total: int, summary: str) -> None:
    click.echo("")
    click.echo(click.style("─" * 78, fg="blue"))
    click.echo(click.style(f"Activity [{number}/{total}] {summary}", bold=True, fg="blue"))


def _adopt_change_summary(step: Step, *, verbose: bool) -> None:
    """Explain the consequence before showing implementation evidence."""
    descriptions = {
        "dependency": (
            "The software or version settings do not match this Prodockit release.",
            "Align the active Python environment and project version settings. "
            "Software may be upgraded or downgraded.",
        ),
        "core": (
            "Some settings or shared files for Prodockit's formatting are missing or outdated.",
            "Update Prodockit settings and managed styles/scripts; retain your custom files.",
        ),
        "choices": (
            "Your diagram and maths choices need to be saved for future runs.",
            "Save these choices in this project.",
        ),
        "mermaid": (
            "Diagram rendering is not ready for this project.",
            "Install the project's diagram tools and, if needed, a browser to draw diagrams.",
        ),
        "maths": (
            "Mathematical notation is not ready for this project.",
            "Install the project's maths tools and connect them to the website.",
        ),
        "csl": (
            "The citation style controls how your citations and references look.",
            "Download and check the citation style selected in your configuration.",
        ),
    }
    if step.status == "wrong":
        click.echo(_bootstrap_warning(f"  Problem:  {step.detail}"))
        click.echo("  Next:     resolve this problem before applying changes.")
    elif step.status == "ok":
        click.echo("  Ready:    no change needed.")
    else:
        why, change = descriptions.get(step.id, (step.summary, step.detail))
        if step.id == "dependency" and not step.commands:
            why = "The project records different software versions from this Prodockit release."
            change = "Update the project version settings; no software installation is needed."
        click.echo(f"  Why:      {why}")
        click.echo(click.style(f"  Change:   {change}", fg="bright_magenta", bold=True))
    # Version changes and dependency scope must remain visible before approval.
    if step.status != "wrong" and (verbose or step.id in {"dependency", "mermaid", "maths"}):
        click.echo(f"  Details:  {step.detail}")
    if verbose:
        for path in step.files:
            click.echo(f"  File:     {path}")
        for command in step.commands:
            click.echo(f"  Command:  {' '.join(command)}")


def _adopt_plan_summary(steps: Sequence[Step]) -> None:
    """Show the assessed changes without repeating the activity walkthrough."""
    click.echo("\nAdopt plan")
    for step in steps:
        if not step.selected or step.status == "wait":
            continue
        if step.status == "wrong":
            click.secho(f"BLOCKED: {step.detail}", fg="bright_magenta", bold=True)
        elif step.status == "warn":
            click.secho(f"WARNING: {step.detail}", fg=(230, 159, 0), bold=True)
        elif step.plan_lines:
            for line in step.plan_lines:
                click.secho(line, fg="green" if line.startswith("READY:") else "bright_magenta")
        elif step.status == "ok":
            click.secho(f"READY: {step.summary}", fg="green")
        elif step.id == "dependency":
            for change in step.detail.split("; "):
                action, _, detail = change.partition(" ")
                if action in {"install", "upgrade", "downgrade", "repair"}:
                    click.secho(f"{action.upper()}: {detail}", fg="bright_magenta")
                else:
                    click.echo(f"CONFIGURE: {change}")
        else:
            click.echo(f"CONFIGURE: {step.summary}")


def _adopt_next_steps(build_command: str) -> None:
    click.echo("Next, check your project:")
    click.echo("  pdk diag")
    click.echo(f"  {build_command}")
    click.echo("The build checks your website locally; it does not publish it.")


def _adopt_blocker_summary(steps: Sequence[Step]) -> None:
    """Put blocking prerequisites before the detailed adoption report."""

    blockers = [step for step in steps if step.selected and step.status == "wrong"]
    if not blockers:
        return
    boundary = click.style("═" * 78, bold=True, fg="bright_magenta")
    click.echo("")
    click.echo(boundary, err=True)
    click.echo(
        click.style("ADOPT CANNOT CONTINUE", bold=True, fg="bright_magenta"),
        err=True,
    )
    click.echo(boundary, err=True)
    details = (step.detail.removeprefix("selected; ") for step in blockers)
    for detail in dict.fromkeys(details):
        click.echo(
            click.style(f"Problem:  {detail}", bold=True, fg="bright_magenta"),
            err=True,
        )
    click.echo(
        _bootstrap_warning("Next:     resolve the problem above, then rerun `pdk adopt`."), err=True
    )
    click.echo(_bootstrap_warning("Result:   no project files have been changed"), err=True)
    click.echo(boundary, err=True)


def _renderer_retry_warning(notice: RetryNotice) -> None:
    """Show a bounded external retry without echoing pages of tool output."""

    delay = int(notice.delay) if notice.delay.is_integer() else notice.delay
    click.echo(
        _bootstrap_warning(
            f"  Warning: {notice.operation} was interrupted. Retrying in {delay}s "
            f"(attempt {notice.attempt + 1} of {notice.maximum_attempts}). "
            "You do not need to do anything."
        ),
        err=True,
    )


@main.command("adopt")
@click.option(
    "--template-config",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Use this compatible template zensical.toml for the settings review instead of GitHub.",
)
@click.option(
    "--configure",
    is_flag=True,
    help="Choose optional components and save the choices for this project.",
)
@click.option(
    "-n",
    "--dry-run",
    is_flag=True,
    help="Show the activities and changes without writing or installing anything.",
)
@click.option(
    "-a",
    "--apply",
    is_flag=True,
    help="Apply the required activities, asking before each change.",
)
@click.option(
    "--offline",
    is_flag=True,
    help="Use only the configured wheelhouse and validated native download cache.",
)
@click.option(
    "--mermaid/--no-mermaid",
    default=None,
    help="Include or omit Mermaid diagram rendering. Omitted unless selected.",
)
@click.option(
    "--maths/--no-maths",
    default=None,
    help="Include or omit MathJax rendering for mathematical notation. Omitted unless selected.",
)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    help="Show early progress and the files and commands behind each activity.",
)
def adopt_command(
    template_config: Path | None,
    configure: bool,
    dry_run: bool,
    apply: bool,
    offline: bool,
    mermaid: bool | None,
    maths: bool | None,
    verbose: bool,
) -> None:
    """Add prodockit components to an existing Zensical document.

    Run this from the directory containing zensical.toml, zensical.yml,
    zensical.yaml, or a compatible mkdocs.yml or mkdocs.yaml used by Zensical,
    with the project's virtual
    environment active. The command changes the active project's packages and
    local project files:
    its final phase offers separately confirmed Git and repository setup.
    It does not configure SSH, editors or Pages, and it never commits or pushes.

    With no mode option it reports what is present. Use --configure to choose
    the independent Mermaid and maths options, --dry-run to review the plan,
    and --apply to perform it one prominent activity at a time.
    """
    if dry_run and apply:
        raise click.UsageError("choose either --dry-run or --apply, not both")
    def progress(message: str) -> None:
        if verbose:
            click.echo(f"[adopt] {message}", err=True)

    progress("checking project location and environment")
    root = Path.cwd()
    _reject_workspace_parent(root, purpose="adopted")
    from prodockit.environment import project_environment_problem

    problem = project_environment_problem(root)
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    if in_venv and problem:
        raise click.ClickException(problem)
    if not in_venv:
        click.secho(
            "WARNING: No virtual environment is active. Adopt will use the running "
            "Python installation for package changes. Create and activate a virtual "
            "environment first unless this is intentional.",
            fg=(230, 159, 0),
            bold=True,
        )
    progress("reading component choices")
    try:
        resolution = resolve_adopt_options(root)
    except AdoptError as error:
        raise click.ClickException(str(error)) from error
    saved = resolution.options
    options = AdoptOptions(
        mermaid=saved.mermaid if mermaid is None else mermaid,
        maths=saved.maths if maths is None else maths,
    )

    if configure:
        # Two separate questions deliberately: a document can contain one
        # without the other, and neither should pull Node into a project by
        # association with the other.
        click.echo("Choose only the optional renderers this document uses.\n")
        options = AdoptOptions(
            mermaid=click.confirm(
                "Does this document contain Mermaid diagrams?",
                default=options.mermaid,
            ),
            maths=click.confirm(
                "Does this document contain mathematical notation?",
                default=options.maths,
            ),
        )
        path = write_adopt_manifest(root, options)
        click.echo(f"\nSaved the choices to {path}.")
        click.echo("Run `prodockit adopt --dry-run` to review the installation activities.")
        return

    if (root / "zensical.toml").is_file():
        try:
            progress("loading template settings (may contact GitHub)")
            click.echo("Checking template settings...")
            snapshot = load_adopt_settings_snapshot(
                offline=offline, local=template_config, reporter=_renderer_retry_warning
            )
        except (OSError, AdoptSettingsError) as error:
            raise click.ClickException(str(error)) from error
        options = replace(options, template_snapshot=snapshot)
        if verbose:
            click.echo(f"Template settings: {snapshot.identity}")
    elif template_config is not None:
        raise click.UsageError("--template-config settings review currently requires zensical.toml")

    progress("assessing project adoption activities")
    try:
        steps = assess_adoption(
            root,
            options,
            retry_reporter=_renderer_retry_warning,
            offline=offline,
            progress=progress if verbose else None,
        )
    except AdoptError as error:
        raise click.ClickException(str(error)) from error
    build_command = adopt_build_command(root)
    progress("assessment complete")

    _adopt_plan_summary(steps)
    if not apply and not verbose:
        if any(step.selected and step.status == "wrong" for step in steps):
            raise click.ClickException("Correct the blocker above, then run `pdk adopt --dry-run`.")
        click.echo("\nPreview only — no changes made.")
        click.echo("Run `pdk adopt --apply` to continue.")
        return

    click.echo(click.style("prodockit adoption — existing documentation project", bold=True))
    click.echo(f"\n  Project:  {root}")
    click.echo(
        "  Mode:     " + ("Apply — ask before each change" if apply else "Preview — no changes")
    )
    click.echo(
        "  Changes:  active project environment and local project files"
    )
    click.echo(
        "  Options:  "
        + " · ".join(
            (
                f"Mermaid {'on' if options.mermaid else 'off'}",
                f"maths {'on' if options.maths else 'off'}",
            )
        )
    )
    override = mermaid is not None or maths is not None
    if resolution.saved:
        choice_detail = f"saved in {resolution.source}"
        if override:
            choice_detail += "; command-line overrides apply to this run"
    else:
        choice_detail = (
            "not configured; Mermaid and maths default off"
            if resolution.source == "defaults"
            else f"{resolution.source}; not yet saved"
        )
        if override:
            choice_detail += "; command-line overrides apply"
    if verbose:
        click.echo(f"  Choices:  {choice_detail}")
        if not resolution.saved:
            click.echo(f"  Will save: {root / ADOPT_MANIFEST} in the Component choices activity")
    if not verbose:
        click.echo("  Use --verbose to see file paths, commands and technical details.")
    click.echo("  Optional: site details and separately confirmed Git/repository setup")
    click.echo("  Excluded: SSH, editors, commits, pushes and Pages configuration")

    _adopt_blocker_summary(steps)

    if (
        apply
        and any(step.needs_work for step in steps)
        and not any(step.selected and step.status == "wrong" for step in steps)
    ):
        click.echo(
            "\nYou'll be asked to approve or skip each group of components "
            "before any changes are made."
        )
        if not click.confirm("Do you want to continue?", default=False):
            click.echo("No changes made. Run `pdk adopt --apply` when you are ready.")
            return

    current_phase = ""
    total = len(steps)
    failed = False
    applied_stages = 0
    apply_blocked = apply and any(step.selected and step.status == "wrong" for step in steps)
    for number, step in enumerate(steps, start=1):
        if step.phase != current_phase:
            current_phase = step.phase
            _adopt_phase_heading(_ADOPT_PHASES.index(step.phase) + 1, step.phase)

        # An earlier installation may expose a later runtime repair. Reassess
        # before each decision rather than trusting the initial readiness state.
        if apply and not apply_blocked:
            step = next(
                item
                for item in assess_adoption(
                    root,
                    options,
                    retry_reporter=_renderer_retry_warning,
                    offline=offline,
                )
                if item.id == step.id
            )

        if not step.selected:
            click.echo(f"{number:2}  SKIP  {step.summary} — not selected for this run")
            continue
        if step.status == "warn":
            click.secho(
                f"{number:2}  WARN  {step.summary} — {step.detail}", fg=(230, 159, 0), bold=True
            )
            continue
        if step.status == "wait":
            click.echo(f"{number:2}  WAIT  {step.summary} — {step.detail}")
            continue
        if step.status == "ok" and not verbose:
            click.echo(f"{number:2}  ok    {step.summary} — ready; no change needed")
            continue

        _adopt_stage_heading(number, total, step.summary)
        _adopt_change_summary(step, verbose=verbose)

        if step.status == "wrong":
            failed = True
            apply_blocked = True
            click.echo(
                "\n  This activity must be corrected before project files can be changed.",
                err=True,
            )
            continue
        if not step.needs_work or not apply or apply_blocked:
            continue
        if not click.confirm("\n  Apply this activity?", default=True):
            click.echo("  skipped")
            continue
        try:
            written = apply_adopt_step(
                root,
                options,
                step.id,
                retry_reporter=_renderer_retry_warning,
                offline=offline,
            )
        except AdoptError as error:
            click.echo(
                _bootstrap_warning(
                    "This activity did not finish. Earlier completed changes are retained."
                ),
                err=True,
            )
            raise click.ClickException(str(error)) from error
        applied_stages += 1
        click.echo("  done")
        if verbose:
            for path in written:
                click.echo(f"    changed {path}")

    if failed:
        raise click.ClickException(
            "the assessment found a blocking activity; correct it and rerun `prodockit adopt`"
        )

    if not apply:
        _adopt_finish_details(root, apply=False, offline=offline)
        outstanding = sum(step.needs_work for step in steps)
        if outstanding:
            mode = "No changes made." if not dry_run else "Dry run complete; no changes made."
            noun = "activity" if outstanding == 1 else "activities"
            click.echo(f"\n{outstanding} selected {noun} need work. {mode}")
            click.echo("Run `prodockit adopt --apply` to apply them.")
        else:
            click.echo("\nAll selected prodockit components are configured.")
            _adopt_next_steps(build_command)
        return

    # Probes can become ready during the per-activity reassessments without an
    # installation. Do not report declined work from the stale initial plan.
    steps = assess_adoption(root, options, retry_reporter=_renderer_retry_warning, offline=offline)
    if applied_stages == 0:
        if any(step.needs_work for step in steps):
            click.echo(_bootstrap_warning("\nADOPTION IS INCOMPLETE — no changes were applied."))
            raise click.ClickException(
                "required activities were declined; rerun `prodockit adopt --apply` to resume"
            )
        else:
            click.echo("\nAll selected prodockit components are already configured.")
            click.echo("No changes made.")
            _adopt_finish_details(root, apply=True, offline=offline)
            _adopt_next_steps(build_command)
        return

    remaining = [step for step in steps if step.selected and step.status not in {"ok", "warn"}]
    if remaining:
        click.echo(_bootstrap_warning("\nADOPTION IS INCOMPLETE"), err=True)
        for step in remaining:
            click.echo(_bootstrap_warning(f"  {step.summary}: {step.detail}"), err=True)
        raise click.ClickException(
            "some activities remain; rerun `pdk adopt --apply` to review and resume"
        )
    click.echo("\nAdoption configuration verified.")
    _adopt_finish_details(root, apply=True, offline=offline)
    if sys.platform == "darwin":
        click.echo(_bootstrap_warning("Refresh your environment before the checks below:"))
        activate = Path(sys.prefix) / "bin" / "activate"
        click.echo(f"  source {shlex.quote(str(activate))}")
    elif sys.platform == "win32":
        click.echo(_bootstrap_warning("=" * 78))
        click.echo(_bootstrap_warning("RESTART YOUR TERMINAL BEFORE CHECKING THE PROJECT"))
        click.echo(
            _bootstrap_warning(
                "Fully close Windows Terminal or VS Code, then reopen it in this project."
            )
        )
        click.echo(f"  Project: {root}")
        activate = str(Path(sys.prefix) / "Scripts" / "Activate.ps1").replace("'", "''")
        click.echo(f"  & '{activate}'")
        click.echo(_bootstrap_warning("=" * 78))
    _adopt_next_steps(build_command)
    if verbose:
        click.echo("Review local changes with `git diff` if this project uses Git.")
    click.echo("Nothing has been committed or pushed.")


@main.command()
@click.option(
    "-r",
    "--root",
    default=".",
    show_default=True,
    help="Project root to scan for version declarations.",
)
@click.option(
    "-p",
    "--package",
    "packages",
    multiple=True,
    help=(
        "Package to manage, repeatable. Defaults to zensical, weasyprint, "
        "prodockit, markdown, pymdown-extensions, pandoc and python - the build "
        "inputs whose version changes this project's own published output."
    ),
)
@click.option(
    "--set",
    "assignments",
    multiple=True,
    metavar="PACKAGE=VERSION",
    help=(
        "Set a version without prompting, repeatable. Implies --no-input, so "
        "any package not named is reported and left untouched."
    ),
)
@click.option(
    "--latest",
    "take_latest",
    is_flag=True,
    help=(
        "Take PyPI's newest release for every package without prompting. "
        "Implies --no-input, so a package with no known newest is left "
        "untouched rather than asked about."
    ),
)
@click.option(
    "--no-input",
    "no_input",
    is_flag=True,
    help=(
        "Never prompt. Packages given a version by --set or --latest are "
        "updated; the rest are reported and left untouched. Implied by both "
        "of those."
    ),
)
@click.option(
    "--check",
    is_flag=True,
    help=(
        "Report and exit non-zero if any package is behind PyPI or "
        "declared inconsistently across files, or any declared shared "
        "file differs from this prodockit release, without writing."
    ),
)
@click.option(
    "--offline",
    is_flag=True,
    help="Skip the PyPI lookup. Only reports what the files already declare.",
)
def pins(
    root: str,
    packages: tuple[str, ...],
    assignments: tuple[str, ...],
    take_latest: bool,
    no_input: bool,
    check: bool,
    offline: bool,
) -> None:
    """Show and update pinned build-input versions across every file that
    declares one.

    A pinned project ends up naming the same version in several places at
    once - a floor in `pyproject.toml`, an exact pin in each CI workflow.
    This finds them all and moves them together, keeping each site's own
    operator, so a floor stays a floor and an exact pin stays exact.

    Run it with no options for an interactive prompt per package: press
    Enter to take the version tested with this installed Prodockit release,
    or type a version. With `--set`, `--latest` or `--no-input` it never
    prompts, so it can run unattended.
    """
    from prodockit.environment import project_environment_problem
    from prodockit.pins import (
        DEFAULT_PACKAGES,
        TESTED_VERSIONS,
        PinError,
        apply_version,
        discover,
        resolve_latest,
    )

    problem = project_environment_problem(root)
    if problem:
        click.secho(
            "WARNING: " + problem + " Pins uses the running Prodockit release for tested defaults; "
            "it changes declarations, not installed packages.",
            fg=(230, 159, 0),
            bold=True,
        )
    selected = tuple(p.lower() for p in packages) or DEFAULT_PACKAGES
    states = discover(root, selected)
    resolve_latest(states, offline=offline)

    chosen: dict[str, str] = {}
    for assignment in assignments:
        name, _, value = assignment.partition("=")
        name = name.strip().lower()
        if not value.strip():
            click.echo(f"Error: --set expects PACKAGE=VERSION, got {assignment!r}", err=True)
            sys.exit(1)
        if name not in states:
            click.echo(
                f"Error: {name!r} is not being managed. Add it with --package {name}.", err=True
            )
            sys.exit(1)
        chosen[name] = value.strip()

    # --- report -----------------------------------------------------------
    any_sites = False
    for state in states.values():
        click.echo(f"\n{state.package}")
        if not state.sites:
            click.echo("  not declared anywhere - nothing to update")
        else:
            any_sites = True
            for site in state.sites:
                click.echo(f"  {site.path}:{site.line}  {site.spec}")
        if not state.on_pypi:
            # A runner label or image tag - inventoried and rewritable, but
            # there is no package index to ask what is newest.
            click.echo("  newest release: not available from PyPI")
        elif state.latest:
            marker = "  <- newer available" if state.is_behind else ""
            click.echo(f"  newest on PyPI: {state.latest}{marker}")
        elif state.latest_error:
            click.echo(f"  newest on PyPI: unknown - {state.latest_error}")
        tested_version = TESTED_VERSIONS.get(state.package)
        if tested_version is not None:
            click.echo(
                f"  tested with installed prodockit {__version__}: "
                f"{tested_version}  <- interactive default"
            )
        if not state.is_consistent:
            click.echo(f"  ⚠ declared inconsistently: {', '.join(state.versions)}")

    shared_states: list[Any] = []
    if check:
        from prodockit.shared_files import SharedFileError, inspect

        try:
            shared_states = list(inspect(root))
        except SharedFileError as error:
            click.echo(f"Error: {error}", err=True)
            raise click.exceptions.Exit(1) from error
        if shared_states:
            _shared_file_report(shared_states)

    if not any_sites and not shared_states:
        click.echo("\nNo version declarations found. Nothing to do.")
        return

    # --- check mode -------------------------------------------------------
    if check:
        problems = [
            f"{s.package} is at {s.current} but {s.latest} is available"
            for s in states.values()
            if s.is_behind
        ] + [
            f"{s.package} is declared inconsistently ({', '.join(s.versions)})"
            for s in states.values()
            if not s.is_consistent
        ]
        shared_problems = [state for state in shared_states if state.status != "current"]
        if problems or shared_problems:
            click.echo("")
            for problem in problems:
                click.echo(f"Drift: {problem}", err=True)
            for state in shared_problems:
                click.echo(
                    f"Drift: {state.file.target} is {state.status}",
                    err=True,
                )
            if shared_problems:
                click.echo(
                    "Run `prodockit shared-files --apply`, review the changes, and commit them."
                )
            raise click.exceptions.Exit(1)
        if shared_states:
            click.echo("\nEvery managed package and shared file is current and consistent.")
        else:
            click.echo("\nEvery managed package is current and consistent.")
        return

    # --- decide -----------------------------------------------------------
    # Naming a version on the command line is a statement that nobody is
    # here to answer a prompt - a release script, a drift job. Prompting
    # for the packages it did not name would hang such a run, and with no
    # stdin to hang on it aborted instead, writing nothing at all: not even
    # the package it had been told explicitly to set.
    quiet = no_input or bool(assignments) or take_latest
    skipped: list[str] = []
    interrupted = False
    for state in states.values():
        if not state.sites or state.package in chosen:
            continue
        if take_latest and state.latest:
            chosen[state.package] = state.latest
            continue
        if quiet:
            skipped.append(state.package)
            continue
        default = TESTED_VERSIONS.get(state.package) or state.latest or state.current
        if default is None:
            continue
        try:
            answer = click.prompt(
                f"\n{state.package}: version to set",
                default=default,
                show_default=True,
            ).strip()
        except click.Abort:
            # Ctrl-C, or stdin ending. It cancels the packages still to
            # come, not the answers already given - those were asked for,
            # and discarding them writes nothing while looking like a run
            # that simply did not get that far.
            interrupted = True
            break
        if answer:
            chosen[state.package] = answer

    # --- apply ------------------------------------------------------------
    updated = 0
    for package, version in chosen.items():
        state = states[package]
        if not state.sites:
            continue
        try:
            changed = apply_version(root, state, version)
        except PinError as error:
            click.echo(f"Error: {error}", err=True)
            sys.exit(1)
        for site in changed:
            if not updated:
                # Separates the rewrites from whatever came last - the
                # report, or a prompt left mid-line by an interrupt.
                click.echo("")
            # site.package is always lower-cased, for lookup against the
            # managed set - name_as_written carries a CI variable's real
            # case (PANDOC_VERSION, not pandoc_VERSION) and must be used
            # here too, or this progress line shows a rewrite that isn't
            # the one apply_version() actually performed.
            new_spec = (
                version
                if site.kind == "version-file"
                else f"{site.name_as_written or site.package}{site.extras}{site.op}{version}"
            )
            click.echo(f"  {site.path}:{site.line}  {site.spec} -> {new_spec}")
            updated += 1

    if skipped:
        click.echo(f"\nLeft untouched (no version given): {', '.join(skipped)}")

    if updated:
        click.echo(f"\nUpdated {updated} declaration(s). Rebuild and diff before committing.")
    elif chosen or not skipped:
        # Only when something *was* asked for. With nothing set and nothing
        # prompted for, "every declaration already matches" would claim a
        # comparison the run never made.
        click.echo("\nNothing to change - every declaration already matches.")

    if interrupted:
        click.echo(
            "\nStopped at the prompt - anything answered above was written, "
            "the rest was left untouched.",
            err=True,
        )
        sys.exit(1)


#: Short names for the commands typed most, and typed repeatedly - while
#: a machine is being brought up, or a submission checked.
#:
#: A table rather than a line each, so the rule is one thing to read and
#: one thing to test. Two aliases did not need it; a third would have
#: meant three places to keep in step, which is how a list starts
#: disagreeing with itself (prodockit-extensions#366).
#:
#: The long names all stay. They are what the User Guide, the changelog
#: and anything anyone has scripted use.
def _repository_children(here: pathlib.Path) -> list[str]:
    """Immediate child repositories, without letting an unreadable entry fail."""

    try:
        children = sorted(here.iterdir())
    except OSError:
        return []
    projects: list[str] = []
    for child in children:
        try:
            if child.is_dir() and (child / ".git").exists():
                projects.append(child.name)
        except OSError:
            continue
    return sorted(projects)


def _reject_workspace_parent(here: pathlib.Path, *, purpose: str) -> None:
    """Refuse a folder which holds projects instead of being one.

    Bootstrap deliberately finishes in the setup/workspace directory on
    Windows because PATH changes require a fresh terminal. This catches the
    easy mistake of running the next project command in that parent directory,
    while leaving diagnostics and Adopt available to intentional non-Git
    projects.
    """

    projects = _repository_children(here)
    if not projects:
        return
    listed = ", ".join(projects[:4]) + (", ..." if len(projects) > 4 else "")
    raise click.ClickException(
        f"{here} holds projects rather than being one ({listed}). "
        f"Open a terminal in the project you want {purpose}, or cd into it."
    )


def _wrong_directory(here: pathlib.Path) -> str:
    """Why this is the wrong place, and where to go instead.

    Written for the terminal it will actually be run in. VS Code opens
    its integrated terminal at the workspace root, and a workspace is
    frequently the folder *holding* the projects rather than one of them -
    so "not a git repository" on its own would be true, unhelpful, and
    exactly the case a reader hits first.
    """

    def is_repo(path: pathlib.Path) -> bool:
        # A directory nobody can read is not a repository as far as this
        # is concerned. `/tmp` holds mounted images whose entries raise
        # on stat, and crashing while explaining a wrong directory is a
        # poor way to explain anything.
        try:
            return (path / ".git").exists()
        except OSError:
            return False

    inside = next((p for p in here.parents if is_repo(p)), None)
    if inside is not None:
        return (
            f"{here} is inside {inside.name}, but not at its top. "
            f"Run this from the project root: cd {inside}"
        )
    projects = _repository_children(here)
    if projects:
        listed = ", ".join(projects[:4]) + (", ..." if len(projects) > 4 else "")
        return (
            f"{here} holds projects rather than being one ({listed}). "
            "Open a terminal in the project you want brought into step, "
            "or cd into it."
        )
    return (
        f"{here} is not a git repository. Run this from the top of the project "
        "you want brought into step."
    )


_TEMPLATE_SYNC_PHASES = (
    "Assess and preview",
    "Compatible Prodockit",
    "Supported toolchain",
    "Apply template update",
)


def _template_sync_phase_heading(number: int) -> None:
    """Use bootstrap's phase boundary for one coherent update command."""

    click.echo("")
    click.echo(click.style("═" * 78, bold=True, fg="bright_blue"))
    click.echo(
        click.style(
            f"Phase {number}/{len(_TEMPLATE_SYNC_PHASES)} — {_TEMPLATE_SYNC_PHASES[number - 1]}",
            bold=True,
            fg="bright_blue",
        )
    )
    click.echo(click.style("═" * 78, bold=True, fg="bright_blue"))


def _template_sync_stage_heading(number: int, total: int, summary: str) -> None:
    click.echo("")
    click.echo(click.style("─" * 78, fg="blue"))
    click.echo(click.style(f"Activity [{number}/{total}] {summary}", bold=True, fg="blue"))


def _template_sync_key(text: str) -> str:
    """Highlight the lines an author needs to find in a long preview."""

    return click.style(text, fg="bright_magenta", bold=True)


def _template_sync_warning(text: str) -> str:
    """Keep cautions visually distinct from actions and phase headings."""

    return click.style(text, fg=_WARNING_COLOUR, bold=True)


def _template_sync_diff(
    project_file: pathlib.Path,
    template_file: pathlib.Path,
    display_path: str,
) -> list[str]:
    """Return a complete unified diff, or an explicit binary-file result."""

    current = project_file.read_bytes()
    incoming = template_file.read_bytes()
    try:
        current_text = current.decode("utf-8").splitlines()
        incoming_text = incoming.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return ["  Binary content differs; a line-by-line diff is not available."]
    return list(
        difflib.unified_diff(
            current_text,
            incoming_text,
            fromfile=f"{display_path} (project)",
            tofile=f"{display_path} (template)",
            lineterm="",
        )
    ) or ["  No textual differences found."]


def _template_sync_force_choice(display_path: str) -> Literal["overwrite", "new", "skip"]:
    """Ask for one safe, explicit decision about an edited file."""

    choice = click.prompt(
        f"Choose how to handle {display_path}",
        type=click.Choice(("overwrite", "new", "skip"), case_sensitive=False),
        default="skip",
        show_choices=True,
    )
    if choice == "overwrite":
        return "overwrite"
    if choice == "new":
        return "new"
    return "skip"


def _template_sync_display_path(path: str | pathlib.Path, project: pathlib.Path) -> str:
    """Show project files relative to the root without disguising outside paths."""

    value = pathlib.Path(path)
    if not value.is_absolute():
        return str(value)
    try:
        return str(value.relative_to(project))
    except ValueError:
        return str(value)


def _run_template_sync_resume(command: Sequence[str], project: pathlib.Path) -> int:
    """Run the remainder under freshly imported code from the installed wheel."""

    return subprocess.run(list(command), cwd=project, check=False).returncode


def _template_sync_is_interactive() -> bool:
    """Whether confirmations can be completed without partial unattended work."""

    # Click 8.2 types ``get_text_stream`` as ``object`` whereas earlier
    # releases exposed a text stream.  ``sys.stdin`` is the same stream here
    # (and is replaced by CliRunner in tests), with a stable typed interface.
    return sys.stdin.isatty()


def _template_sync_command(command: Sequence[str]) -> str:
    """Render a copyable command without losing paths containing spaces."""

    return subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command)


def _run_template_sync(
    do_apply: bool,
    verbose: bool,
    push: bool,
    local_only: bool,
    force: tuple[str, ...],
    github: str | None,
    surrey: str | None,
    template_path: str | None = None,
    offline: bool = False,
    accept_prodockit: bool = False,
    accept_adopt: bool = False,
    resume_version: str | None = None,
    review_all: bool = False,
) -> None:
    """Drive the prerequisite and template phases, reporting each stage.

    Separate from the click function so the whole run is reachable from a
    test without going through the command line, and so the ordering the
    phases depend on lives somewhere it can be read in one piece.
    """
    from collections.abc import Iterable

    from prodockit.diagnostics import MetadataRepairError, distribution_metadata_problems
    from prodockit.shared_files import SharedFileError
    from prodockit.shared_files import apply as apply_shared_files
    from prodockit.shared_files import drift as shared_file_drift
    from prodockit.shared_files import inspect as inspect_shared_files
    from prodockit.template_prerequisites import (
        install_prodockit,
        installed_prodockit_version,
        plan_prodockit,
    )
    from prodockit.template_sync import (
        FILE_ACTIONS,
        MANIFEST_FILE,
        STAMP_FILE,
        FileAction,
        Manifest,
        TemplateSyncError,
        append_ignores,
        append_log,
        apply_config_changes,
        apply_file_actions,
        apply_seeds,
        atomic_write,
        author_asset_seeds,
        baseline_report,
        blocking_changes,
        branch_name,
        classification_report,
        config_changes,
        default_branch,
        derive_baseline,
        edited_managed_stylesheets,
        git_reader,
        git_runner,
        ignore_the_log,
        leftovers,
        load_manifest,
        missing_ignores,
        missing_seeds,
        now,
        partition_ignored_paths,
        pending_writes,
        plan_template_files,
        prodockit_requirement,
        publish,
        publish_blockers,
        read_applied_release,
        read_config,
        read_stamp,
        resolve_template,
        restore_template_records,
        review_url,
        stage_changes,
        start_branch,
        submit_for_review,
        template_release,
        update_report,
        write_stamp,
        written_report,
    )
    from prodockit.toolchain import plan as plan_supported_toolchain

    project = pathlib.Path.cwd()
    from prodockit.environment import project_environment_problem

    problem = project_environment_problem(project)
    if problem:
        raise click.ClickException(problem)
    # Run from the project, and only from its root. A subdirectory would
    # half-work: git resolves upwards so the branch and the staging would
    # land correctly, while every path this writes is relative to here and
    # would be created in the wrong place. Failing outright is the only
    # honest answer to being in the wrong directory.
    if not (project / ".git").exists():
        raise TemplateSyncError(_wrong_directory(project))
    if resume_version is not None:
        distribution_version = installed_prodockit_version()
        if __version__ != resume_version or distribution_version != resume_version:
            raise TemplateSyncError(
                "Prodockit installation completed, but the fresh process loaded "
                f"code {__version__} and distribution metadata {distribution_version} "
                f"instead of the required {resume_version}. The template update remains "
                "unapplied; check the active interpreter and rerun the command"
            )
    if push and not do_apply:
        raise TemplateSyncError(
            "--push sends an applied update to GitHub or GitLab, so use it with "
            "--apply: prodockit template-sync --apply --push"
        )
    if local_only and not do_apply:
        raise TemplateSyncError(
            "--local-only changes how an applied update is finished, so use it with "
            "--apply: prodockit template-sync --apply --local-only"
        )
    if local_only and push:
        raise TemplateSyncError(
            "--local-only and --push choose different destinations. Use one or the other"
        )
    if do_apply:
        try:
            metadata_problems = distribution_metadata_problems()
        except MetadataRepairError as error:
            raise TemplateSyncError(
                f"the active environment's distribution metadata could not be checked: {error}. "
                "Run `pdk diag` before applying the template update"
            ) from error
        if metadata_problems:
            raise TemplateSyncError(
                "the active environment has ambiguous Prodockit or Zensical metadata: "
                f"{'; '.join(metadata_problems)}. Run `pdk diag --apply`, then rerun "
                "`pdk template-sync --apply`; nothing has been changed"
            )
    git = git_runner(project)

    from prodockit.tools import find
    from prodockit.windows_terminal import prepare_template_environment

    prepare_template_environment(project)
    try:
        origin_result = subprocess.run(
            [find("git"), "-C", str(project), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except OSError as error:
        raise TemplateSyncError("Git is unavailable. Run pdk diag before Template Sync.") from error
    origin_remote = origin_result.stdout.strip()

    started = now()
    logged: list[str] = []

    def say(text: str = "") -> None:
        """Prints, and keeps the line for the log."""
        click.echo(text)
        logged.append(click.unstyle(text))

    def say_detail(text: str = "") -> None:
        """Keep diagnostic detail in the log; show it with --verbose."""
        if verbose:
            click.echo(text)
        logged.append(click.unstyle(text))

    def say_key(text: str) -> None:
        """Show an actionable summary line in purple and log it as plain text."""

        say(_template_sync_key(text))

    def say_warning(text: str) -> None:
        """Show a warning in amber and log it as plain text."""

        say(_template_sync_warning(text))

    def say_report(
        render: Callable[..., Iterable[str]], *args: Any, details_only: bool = False
    ) -> None:
        """A block the terminal may want in summary and the log always in full.

        Rendered twice rather than once: the reports are pure functions
        over data already computed, and a log that only holds what the
        terminal was asked for is no use for diagnosing the run that did
        not ask for --verbose.
        """
        if verbose or not details_only:
            for line in render(*args, verbose=verbose):
                click.echo(f"  {line}")
        logged.extend(f"  {line}" for line in render(*args, verbose=True))

    try:
        _template_sync_phase_heading(1)
        say("Checking this project for template updates...")
        say_detail()

        # 1. Which template this project tracks.
        if template_path:
            # Named outright, so nothing is derived and nothing is fetched.
            template = pathlib.Path(template_path).resolve()
            say_detail(f"Template source: {template} (--template-path)")
        else:
            template_remote = resolve_template(origin_remote or None, github=github, surrey=surrey)
            say_detail(f"Template source: {template_remote}")
            template, how = _template_checkout(project, template_remote)
            say_detail(f"Template checkout: {template} ({how})")

        say_detail()

        # 2. What the manifest says.
        manifest_path = template / MANIFEST_FILE
        if not manifest_path.exists():
            raise TemplateSyncError(
                f"{template} has no {MANIFEST_FILE} - it is not a prodockit template, "
                "or predates the manifest"
            )
        manifest = load_manifest(manifest_path.read_text(encoding="utf-8"))
        requirements_path = template / "requirements.txt"
        package_requirement = (
            prodockit_requirement(requirements_path.read_text(encoding="utf-8"))
            if requirements_path.exists()
            else None
        )
        package_plan = plan_prodockit(
            template, installed=__version__, offline=offline, project=project
        )
        if package_requirement:
            say_detail(f"Template Prodockit declaration: {package_requirement.specifier}")
        say_detail(f"Template-compatible Prodockit release: {package_plan.target}")
        files = subprocess.run(
            ["git", "-C", str(template), "ls-files"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        ).stdout.split()
        template_config_path = template / "zensical.toml"
        template_config = (
            read_config(template_config_path.read_text(encoding="utf-8"))
            if template_config_path.is_file()
            else {}
        )
        configured_seeds = author_asset_seeds(template_config, files)
        say_report(classification_report, manifest, files, details_only=True)
        say_detail()

        # 3. Where this project came from.
        stamp = read_stamp(project)
        owned = [f for f in files if manifest.owner(f) == "template"]

        def blob_of(path: pathlib.Path) -> str | None:
            if not path.exists():
                return None
            return subprocess.run(
                ["git", "-C", str(template), "hash-object", str(path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            ).stdout.strip()

        versions = subprocess.run(
            ["git", "-C", str(template), "rev-list", "--first-parent", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        ).stdout.split()
        previous_applied_release = read_applied_release(project)
        wanted_applied_release = (
            template_release(template, versions[0]) if versions else None
        ) or previous_applied_release
        trees: dict[str, dict[str, str]] = {}

        def blob_at(version: str, path: str) -> str | None:
            if version not in trees:
                listing = subprocess.run(
                    ["git", "-C", str(template), "ls-tree", "-r", version],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                ).stdout.splitlines()
                trees[version] = {
                    name: meta.split()[2]
                    for meta, name in (line.split("\t", 1) for line in listing)
                }
            return trees[version].get(path)

        baseline = derive_baseline(
            owned,
            lambda p: blob_of(project / manifest.rename(p)),
            [stamp] if stamp else versions,
            blob_at,
        )
        say_detail(
            "Comparison point: "
            + ("recorded by an earlier sync" if stamp else "worked out from file contents")
        )
        say_report(baseline_report, baseline, details_only=True)
        say_detail()

        # The incoming rules govern this run, even when they classify their
        # own audit copy as template-owned. Record that copy separately at
        # finalization, together with the applied-release stamp.
        incoming_manifest = manifest_path.read_bytes()
        local_manifest_path = project / MANIFEST_FILE
        local_manifest = (
            local_manifest_path.read_bytes() if local_manifest_path.is_file() else None
        )
        manifest_needs_update = local_manifest != incoming_manifest
        if manifest_needs_update and local_manifest is not None:
            recorded_version = stamp or baseline.version
            recorded_blob = blob_at(recorded_version, MANIFEST_FILE) if recorded_version else None
            local_blob = blob_of(local_manifest_path)
            # Earlier Template Sync releases advanced the stamp but left this
            # audit copy behind. Any exact historical template blob is safe to
            # refresh; a genuinely edited copy is not.
            history = subprocess.run(
                ["git", "-C", str(template), "rev-list", "--objects", "HEAD", "--", MANIFEST_FILE],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            if history.returncode:
                raise TemplateSyncError("could not verify the ownership manifest history")
            historical_blobs = {
                line.split(" ", 1)[0]
                for line in history.stdout.splitlines()
                if line.endswith(" " + MANIFEST_FILE)
            }
            if local_blob != recorded_blob and local_blob not in historical_blobs:
                raise TemplateSyncError(
                    f"{MANIFEST_FILE} differs from the recorded template copy. "
                    "It may contain local edits, so Template Sync will not overwrite it. "
                    "Review and back up those edits, then restore the recorded copy or "
                    "remove the local audit copy before rerunning; neither the manifest "
                    "nor applied-release stamp was changed"
                )

        # 4. Whether it is safe to write.
        dirty = [
            line[3:]
            for line in subprocess.run(
                ["git", "-C", str(project), "status", "--porcelain"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            ).stdout.splitlines()
        ]
        blocked = blocking_changes(
            manifest,
            [
                path for path in dirty
                if path not in configured_seeds and path != MANIFEST_FILE
            ],
        )
        if blocked:
            raise TemplateSyncError(
                "these files have changes that have not been committed, and the "
                f"template may need to update them: {', '.join(blocked)}. Commit or "
                "undo those changes, then run template-sync again; nothing has been "
                "changed by this run"
            )

        # 5 and 6. What would change.
        try:
            incoming_shared = inspect_shared_files(project, template)
        except SharedFileError as error:
            raise TemplateSyncError(str(error)) from error
        shared_targets = {state.file.target for state in incoming_shared}
        plan = plan_template_files(
            manifest,
            [
                path for path in files
                if path not in shared_targets
                and path not in configured_seeds
                and path != MANIFEST_FILE
            ],
            lambda p: blob_of(project / manifest.rename(p)),
            lambda p: blob_at(versions[0], p) if versions else None,
            baseline,
            force=force,
            review_all=review_all,
        )

        # 7 to 9. Work out every change before reporting, including shared
        # settings and starter files. A preview that reports only ordinary
        # template files is not a preview of what --apply will do.
        ignores_path = project / ".gitignore"
        ignores = missing_ignores(
            manifest,
            ignores_path.read_text(encoding="utf-8").splitlines() if ignores_path.exists() else [],
        )
        stale = leftovers(
            manifest,
            subprocess.run(
                ["git", "-C", str(project), "ls-files"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            ).stdout.split(),
            template_files=files,
        )

        config_path = project / "zensical.toml"
        added: list[str] = []
        updated: list[str] = []
        try:
            adopt_options = resolve_adopt_options(project).options
        except AdoptError as error:
            raise TemplateSyncError(f"Adopt choices could not be read: {error}") from error
        excluded_assets = component_asset_exclusions(adopt_options)
        if config_path.exists():
            project_config = read_config(config_path.read_text(encoding="utf-8"))
            added, updated = config_changes(
                manifest,
                template_config,
                project_config,
                excluded_assets=excluded_assets,
            )

        # Treat the incoming template as the reviewed source for every build
        # input managed by `pdk pins`, not only Prodockit and Zensical. The
        # resulting deterministic, offline alignment is applied below before
        # the branch is committed and sent for review (#705).
        shared_drift = shared_file_drift(incoming_shared)

        adopt_steps = (
            []
            if package_plan.needs_work
            else assess_adoption(
                project,
                adopt_options,
                retry_reporter=_renderer_retry_warning,
                offline=offline,
            )
        )
        adopt_blockers = [step for step in adopt_steps if step.selected and step.status == "wrong"]
        adopt_work = [step for step in adopt_steps if step.needs_work]

        pending = pending_writes(plan, project, lambda p: (template / p).read_bytes())
        seeds = missing_seeds(
            Manifest(
                project_owns=manifest.project_owns,
                seed=tuple(dict.fromkeys([*manifest.seed, *configured_seeds])),
                renames=manifest.renames,
            ),
            lambda name: (project / name).exists(),
        )
        # The stamp counts as work of its own. A template release that
        # only reclassifies files leaves every file identical, so nothing
        # else is pending - but the project now matches a newer version
        # than the stamp records, and leaving it stale makes the *next*
        # run derive its baseline from the wrong place and report
        # unedited files as edited.
        wanted_stamp = versions[0] if versions else (baseline.version or "")
        stamp_is_stale = bool(baseline.version) and (
            read_stamp(project) != wanted_stamp
            or (
                wanted_applied_release is not None
                and previous_applied_release != wanted_applied_release
            )
        )
        work_needed = bool(
            pending
            or seeds
            or added
            or updated
            or ignores
            or shared_drift
            or stamp_is_stale
            or manifest_needs_update
        )

        # Normal mode answers the author's questions and stops. Diagnostic
        # classification, baseline and every routine filename remain in
        # --verbose and in the always-detailed log.
        decisions = [action for action in plan if action.action in {"keep", "forced"}]
        summary_actions = list(pending)
        summary_actions.extend(action for action in decisions if action not in summary_actions)

        say_key(
            "Changes available:"
            if work_needed or package_plan.needs_work or adopt_work
            else "Result:"
        )
        terminal_actions = plan if verbose else summary_actions
        for line in update_report(terminal_actions, verbose=verbose):
            say_key(f"  {line}")
        if not verbose:
            logged.extend(f"  {line}" for line in update_report(plan, verbose=True))

        if seeds:
            say_key(f"  Starter files to add: {len(seeds)}")
            for path in seeds:
                say_detail(f"      {manifest.rename(path)}")
        if added or updated:
            say_key(
                "  Project settings to update: "
                f"{len(added) + len(updated)} "
                f"({len(added)} new, {len(updated)} changed)"
            )
            for key in added:
                say_detail(f"      add {key}")
            for key in updated:
                say_detail(f"      update {key}")
        if ignores:
            say_key(f"  Other project setup updates: {len(ignores)}")
            for entry in ignores:
                say_detail(f"      {entry}")
        if shared_drift:
            say_key(f"  Shared files to refresh: {len(shared_drift)}")
            for state in shared_drift:
                say_detail(f"      {state.file.target}")
        if manifest_needs_update:
            say_key(f"  Template ownership audit copy to refresh: {MANIFEST_FILE}")
        if stamp_is_stale and not (
            pending or seeds or added or updated or ignores or manifest_needs_update
        ):
            say_key(
                "  The saved template version needs refreshing; no project content will change."
            )
        if wanted_applied_release and previous_applied_release != wanted_applied_release:
            before = previous_applied_release or "not recorded"
            say_key(
                f"  Template release after a successful apply: {before} -> {wanted_applied_release}"
            )
        _template_sync_phase_heading(2)
        _template_sync_stage_heading(1, 1, "Use the template-compatible Prodockit")
        package_say = say_key if package_plan.needs_work else say
        package_say(f"  Action:   {package_plan.action.upper()}")
        package_say(f"  Current:  Prodockit {package_plan.installed}")
        compatible = " or later" if package_plan.minimum else ""
        package_say(f"  Required: Prodockit {package_plan.target}{compatible} (incoming template)")
        package_say(
            f"  Will do:  install {package_plan.specifier} in the active interpreter"
            if package_plan.needs_work
            else "  Will do:  verify the active interpreter meets the template requirement"
        )
        say(f"  Command:  {_template_sync_command(package_plan.command)}")
        say(
            "  Network:  not required; no installation will run"
            if not package_plan.needs_work
            else (
                "  Network:  disabled; use the configured wheelhouse"
                if offline
                else (
                    "  Network:  may use PyPI or the configured mirror; "
                    "validated cache may satisfy it"
                )
            )
        )
        say(
            "  Result:   fresh-process handoff required"
            if package_plan.needs_work
            else "  Result:   compatible release already active; no installation"
        )
        if package_plan.action == "downgrade":
            say_warning(
                "  Warning:  the newer installed release is not the template's paired "
                "release; website and PDF output may change after alignment"
            )

        _template_sync_phase_heading(3)
        if package_plan.needs_work:
            _template_sync_stage_heading(1, 1, "Preview and apply Adopt alignment")
            say_key("  Action:   ALIGN")
            say_key(
                f"  Current:  will be assessed by Prodockit {package_plan.target} "
                "after the fresh-process handoff"
            )
            say_key(
                "  Will do:  run Adopt's supported-toolchain and project integration activities"
            )
            say("  Command:  internal equivalent of `pdk adopt --apply`")
            say("  Files:    active environment and Adopt-managed project files")
            say(
                "  Network:  disabled; use configured caches"
                if offline
                else (
                    "  Network:  only installers in the Adopt plan may need it; "
                    "retries and mirrors apply"
                )
            )
        else:
            selected_steps = [step for step in adopt_steps if step.selected]
            for number, step in enumerate(selected_steps, start=1):
                _template_sync_stage_heading(number, len(selected_steps), step.summary)
                action = (
                    "WAIT"
                    if step.status == "wait"
                    else ("CHECK" if not step.needs_work else "CONFIGURE")
                )
                if step.id == "dependency" and step.needs_work:
                    action = "ALIGN"
                step_say = say_key if step.needs_work else say
                step_say(f"  Action:   {action}")
                step_say(f"  Current:  {step.detail}")
                step_say(
                    "  Will do:  no change"
                    if not step.needs_work
                    else "  Will do:  apply this Adopt activity before the template update"
                )
                for command in step.commands:
                    say(f"  Command:  {_template_sync_command(command)}")
                for step_path in step.files:
                    step_say(f"  File:     {_template_sync_display_path(step_path, project)}")
            if not adopt_work and not adopt_blockers:
                say("  Result:   Adopt reports the supported combination is already configured")

        kept = [action for action in plan if action.action == "keep"]
        forced = [action for action in plan if action.action == "forced"]
        interactive = _template_sync_is_interactive()
        reviewed_sidecars: set[str] = set()
        stylesheet_edits = edited_managed_stylesheets(plan)
        if stylesheet_edits:
            say()
            say_warning("Warning - managed stylesheet changes found:")
            for path in stylesheet_edits:
                say_warning(f"    {path}")
            say_warning("  pdk.css and pdk-pdf.css are supplied and updated by prodockit.")
            say_warning("  Move website changes to extra.css and PDF-only changes to print.css.")
            say_warning(
                "  Then use --review-all, or --force FILE-PATH for one file, to compare "
                "the managed copy and choose overwrite, .new, or skip."
            )
        if kept:
            say()
            say_warning("Your edited files are protected:")
            say_warning("  Without review, your versions stay unchanged.")
            if local_only:
                say_warning("  Template copies will be saved beside them as .new files for review.")
            else:
                say_warning("  A normal --apply stops before changing anything until you decide.")
                say_warning(
                    "  Use --apply --local-only to save template copies as .new files for review."
                )
            say_warning(
                "  Add `--review-all` to compare every listed file, or add "
                "`--force FILE-PATH` for selected files."
            )
        if forced:
            say()
            say_warning("Files selected for review require a decision:")
            say_warning("  An applied run shows each diff before asking what to do.")
            say_warning("  The safe default skips the file without changing or copying it.")

        if do_apply and forced and not package_plan.needs_work:
            if not interactive:
                raise TemplateSyncError(
                    "reviewing edited files needs an interactive terminal to show each diff "
                    "and choose overwrite, .new, or skip; no template file has been changed"
                )
            resolved: dict[str, FileAction] = {}

            for forced_action in forced:
                say()
                say_key(f"Review required: {forced_action.project_path}")
                for diff_line in _template_sync_diff(
                    project / forced_action.project_path,
                    template / forced_action.path,
                    forced_action.project_path,
                ):
                    say(diff_line)
                choice = _template_sync_force_choice(forced_action.project_path)
                if choice == "new":
                    resolved[forced_action.project_path] = FileAction(
                        forced_action.path,
                        forced_action.project_path,
                        "keep",
                        FILE_ACTIONS["keep"],
                    )
                    reviewed_sidecars.add(forced_action.project_path)
                    say_warning(
                        f"  Decision: preserve {forced_action.project_path}; save the incoming "
                        f"version as {forced_action.project_path}.new"
                    )
                elif choice == "skip":
                    resolved[forced_action.project_path] = FileAction(
                        forced_action.path,
                        forced_action.project_path,
                        "same",
                        "left unchanged by explicit choice",
                    )
                    say_warning(
                        f"  Decision: skip {forced_action.project_path}; leave it unchanged "
                        "without creating a .new file"
                    )
                else:
                    resolved[forced_action.project_path] = forced_action
                    say_key(f"  Decision: overwrite {forced_action.project_path}")
            plan = [resolved.get(item.project_path, item) for item in plan]
            pending = pending_writes(plan, project, lambda p: (template / p).read_bytes())
            kept = [action for action in plan if action.action == "keep"]
            forced = [action for action in plan if action.action == "forced"]

        if stale:
            say_detail(f"Older template files left alone: {len(stale)}")
            for path in stale:
                say_detail(f"      {path}")
            if any(path.startswith("tools/mathjax/") for path in stale):
                say_warning(
                    "  Retired tools/mathjax files remain. Review and remove them if "
                    "unused; JIT MathJax no longer selects them automatically. "
                    "Keep an intentional pdf_tex2svg_script override only if it passes "
                    "`pdk diag`. Template Sync does not delete project files."
                )

        def explain_environment_only_update() -> None:
            """Explain an environment-only prerequisite update."""
            say("No template files need changing, so there is nothing to commit or push.")
            say("After aligning Prodockit and Adopt, rebuild the Pages or documentation pipeline.")
            say(
                "The rebuild is still needed: it republishes the website and PDF using "
                "the supported toolchain even though no template file changed."
            )

        say()
        if not do_apply:
            _template_sync_phase_heading(4)
            _template_sync_stage_heading(1, 1, "Apply the reviewed template update")
            say("  Action:   PREVIEW")
            say("  Will do:  no changes in preview mode")
            say("  Result:   template files, metadata, environment, and branches are unchanged")
            if work_needed:
                say("Preview only - no template changes have been made.")
                say("Add `--apply` to the command you just ran to make these changes.")
            elif package_plan.needs_work or adopt_work:
                explain_environment_only_update()
            elif kept:
                say("No safe changes need applying; the files you edited remain unchanged.")
            else:
                say("Your project is already up to date with the template.")
            return

        unresolved_kept = [
            action for action in kept if action.project_path not in reviewed_sidecars
        ]
        if unresolved_kept and not local_only:
            say_warning("The update needs a decision before it can be sent for approval.")
            say_warning("Your edited template files have not been changed.")
            say_warning(
                "Rerun with --review-all to decide every listed file, use "
                "--force FILE-PATH for selected files, or use --apply --local-only "
                "for a manual review."
            )
            say_warning("Nothing has been changed, committed, or sent.")
            return

        # Both environment stages precede the first template mutation and the
        # update branch. A non-interactive mismatch must opt into both now, so
        # it cannot install Prodockit and then stop halfway waiting for Adopt.
        if package_plan.needs_work:
            if not interactive and (not accept_prodockit or not accept_adopt):
                raise TemplateSyncError(
                    "non-interactive apply needs both --accept-prodockit and --accept-adopt "
                    "before changing the active environment; the template remains unapplied"
                )
            if not accept_prodockit and not click.confirm(
                f"\nInstall {package_plan.specifier} in the active environment?",
                default=False,
            ):
                say("Stopped safely. No template files, metadata, or branch were changed.")
                return
            _template_sync_stage_heading(1, 2, f"{package_plan.action.title()} Prodockit")
            say(f"  Action:   {package_plan.action.upper()}")
            say(f"  Command:  {_template_sync_command(package_plan.command)}")
            install_prodockit(
                package_plan,
                root=project,
                reporter=_renderer_retry_warning,
            )
            say("  Result:   installation completed; handing off to fresh code")

            resume = [
                sys.executable,
                "-m",
                "prodockit",
                "template-sync",
                "--apply",
                "--template-path",
                str(template),
                "--resume-version",
                package_plan.target,
            ]
            if verbose:
                resume.append("--verbose")
            if push:
                resume.append("--push")
            if local_only:
                resume.append("--local-only")
            if offline:
                resume.append("--offline")
            if accept_prodockit:
                resume.append("--accept-prodockit")
            if accept_adopt:
                resume.append("--accept-adopt")
            if review_all:
                resume.append("--review-all")
            for path in force:
                resume.extend(("--force", path))
            say(f"  Command:  {_template_sync_command(resume)}")
            result = _run_template_sync_resume(resume, project)
            if result:
                raise TemplateSyncError(
                    f"the fresh Prodockit {package_plan.target} process exited with status "
                    f"{result}; the template remains unapplied. Rerun the same command to resume"
                )
            return

        if adopt_blockers:
            raise TemplateSyncError(
                "Adopt cannot prepare this project: "
                + "; ".join(f"{step.summary}: {step.detail}" for step in adopt_blockers)
                + ". The template remains unapplied"
            )

        adopt_written: list[pathlib.Path] = []
        if adopt_work:
            if not interactive and not accept_adopt:
                raise TemplateSyncError(
                    "non-interactive apply needs --accept-adopt before changing the active "
                    "environment or project; the template remains unapplied"
                )
            if not accept_adopt and not click.confirm(
                "\nRun Adopt to align the supported toolchain and project?",
                default=False,
            ):
                say("Stopped safely. No template files, metadata, or branch were changed.")
                return
            say_warning(
                "  Warning:  Adopt may install or downgrade software and update only "
                "the project files shown above"
            )
            try:
                adopt_written = apply_adoption(
                    project,
                    adopt_options,
                    retry_reporter=_renderer_retry_warning,
                    offline=offline,
                )
            except AdoptError as error:
                raise TemplateSyncError(
                    f"Adopt did not complete: {error}. The template remains unapplied; "
                    "correct the reported prerequisite and rerun the same command"
                ) from error
            say("  Result:   Adopt applied and verified the supported combination")

            # Adopt can rewrite zensical.toml.  The preview plan was calculated
            # from the file as it existed before Adopt, so rebase the remaining
            # template-owned settings onto the configuration now on disk.  A
            # stale plan can otherwise add a setting twice, undo Adopt's work,
            # or try to patch a table layout which no longer exists (#913).
            if config_path.exists():
                project_config = read_config(config_path.read_text(encoding="utf-8"))
                added, updated = config_changes(
                    manifest,
                    template_config,
                    project_config,
                    excluded_assets=excluded_assets,
                )

        review_work_needed = work_needed or bool(adopt_written)
        if not review_work_needed:
            # A package-only handoff can finish with no project diff. Avoid an
            # empty historical update branch, but explain the required rebuild.
            if resume_version is not None:
                explain_environment_only_update()
            else:
                say("Your project is already up to date with the template. Nothing was changed.")
            return

        _template_sync_phase_heading(4)

        # 10, first: the branch, before anything is written.
        name = branch_name(baseline.version or "unknown")
        if not start_branch(git, name):
            raise TemplateSyncError(
                f"could not create or open the separate update branch {name}. "
                "Nothing has been changed"
            )
        say(f"Applying the update on a separate branch: {name}")

        written = apply_file_actions(plan, project, lambda p: (template / p).read_bytes())
        written += apply_seeds(
            manifest,
            project,
            lambda p: (template / p).read_bytes(),
            configured_seeds,
        )
        # Everything else a run writes: the shared files it merges, and the
        # stamp. Staged alongside, or a reader is handed a half-staged change
        # and has to work out for themselves which parts belong to it.
        adopt_paths = [
            path.relative_to(project).as_posix()
            for path in adopt_written
            if path.is_relative_to(project)
        ]
        also_written, ignored_adopt_paths = partition_ignored_paths(project, adopt_paths)
        if ignored_adopt_paths:
            say_detail(
                "Adopt local assets: kept "
                f"{len(ignored_adopt_paths)} Git-ignored file(s) outside review staging"
            )

        if config_path.exists() and (added or updated):
            from prodockit.config_integrity import before_write

            proposed_config = apply_config_changes(
                config_path.read_text(encoding="utf-8"),
                template_config,
                added,
                updated,
                excluded_assets=excluded_assets,
            )
            before_write(config_path, proposed_config, TemplateSyncError)
            config_path.write_text(proposed_config, encoding="utf-8")
            say_detail(f"zensical.toml: {len(added)} settings added, {len(updated)} updated")
            also_written.append("zensical.toml")

        if ignores:
            ignores_path.write_text(
                append_ignores(
                    ignores_path.read_text(encoding="utf-8") if ignores_path.exists() else "",
                    ignores,
                ),
                encoding="utf-8",
            )
            say_detail(f".gitignore: {len(ignores)} entries added")
            also_written.append(".gitignore")

        try:
            refreshed_shared = apply_shared_files(
                project, shared_file_drift(inspect_shared_files(project, template))
            )
        except SharedFileError as error:
            raise TemplateSyncError(str(error)) from error
        if refreshed_shared:
            also_written.extend(refreshed_shared)
            say(f"Shared files: refreshed {len(refreshed_shared)} managed file(s)")
        also_written = list(dict.fromkeys(also_written))

        verified_toolchain = plan_supported_toolchain(project, offline=True, fresh=True)
        if verified_toolchain.blocked or verified_toolchain.needs_work:
            raise TemplateSyncError(
                "the applied template declarations do not match the installed supported "
                f"combination: {verified_toolchain.detail}. The update remains local on "
                "its review branch and has not been sent"
            )
        say("Supported toolchain: verified after applying template declarations")

        say()
        say("Changes made:")
        say_report(written_report, written)

        # 10, last: publish the validated audit copy and stamp as one review
        # unit. A filesystem cannot replace two paths in one syscall, so keep
        # exact pre-apply bytes and restore both if either replacement or Git
        # staging fails. The eventual Git commit makes the pair atomic to
        # everyone receiving the update.
        originals = {
            name: (project / name).read_bytes() if (project / name).is_file() else None
            for name in (MANIFEST_FILE, STAMP_FILE)
        }
        try:
            if manifest_needs_update:
                atomic_write(local_manifest_path, incoming_manifest)
                also_written.append(MANIFEST_FILE)
            if baseline.version or manifest_needs_update:
                write_stamp(project, wanted_stamp, wanted_applied_release)
                also_written.append(STAMP_FILE)
            if not stage_changes(git, [w.path for w in written] + also_written):
                raise TemplateSyncError("could not stage the applied template update")
        except (OSError, TemplateSyncError) as error:
            restore_template_records(project, originals)
            raise TemplateSyncError(
                f"{error}; the ownership audit copy and applied-release stamp "
                "were left unchanged"
            ) from error

        def undo_unfinished_record() -> None:
            """Keep the two audit files old when review/publishing is declined."""
            restore_template_records(project, originals)
            if not git(["git", "add", "-A", "--", MANIFEST_FILE, STAMP_FILE]):
                raise TemplateSyncError(
                    "could not restage the previous ownership audit copy and release "
                    "stamp; review the two files before retrying Template Sync"
                )

        say()
        if local_only or reviewed_sidecars:
            say("The changes are ready for you to review.")
            say("Nothing has been committed or sent to GitHub or GitLab.")
            say_detail("Git detail: the changes are staged but not committed.")
            return

        read = git_reader(project)
        target = default_branch(read)
        if target is None:
            undo_unfinished_record()
            raise TemplateSyncError(
                "cannot find the main branch to update. The changes remain ready on "
                f"{name}; nothing has been sent to GitHub or GitLab"
            )

        version = wanted_stamp[:9] if wanted_stamp else "the template"
        message = f"Sync with the template at {version}"

        if not push:
            if not origin_remote:
                undo_unfinished_record()
                raise TemplateSyncError(
                    "this project has no origin to receive the update. The changes remain "
                    f"ready on {name}; nothing has been sent"
                )
            say("Saving the template update and sending it for review...")
            try:
                merge_request = submit_for_review(git, origin_remote, target, message)
            except TemplateSyncError:
                # Keep a failed network submission retryable through the same
                # author-facing command. The files may already be committed,
                # but restoring the previous stamp makes the next --apply see
                # unfinished sync work and publish the branch again. Without
                # this, recovery would require the Git commands this path is
                # specifically intended to remove.
                undo_unfinished_record()
                raise
            say()
            if merge_request:
                say("Created a merge request in GitLab.")
                say("Open the project in GitLab, review the update, and approve its merge.")
            else:
                say("Sent the update branch to GitHub.")
                say(f"Open the project in GitHub and choose Compare & pull request for {name}.")
            if url := review_url(origin_remote, name, target):
                say(f"Review it here: {url}")
            say("No Git commands are needed.")
            return

        # 11: onto the branch the host actually builds from. A sync sitting
        # on an update branch publishes nothing - a pipeline guarded on the
        # default branch never sees it - so a reader who wanted their site
        # rebuilt is not finished until this happens.
        blockers = publish_blockers(read, target, name)
        if blockers:
            undo_unfinished_record()
            say("The changes are ready, but cannot be sent directly to the main project:")
            for problem in blockers:
                say(f"  - {problem}")
            say("Nothing has been committed or sent to GitHub or GitLab.")
            return

        say("Ready to update the main project directly:")
        say(f"  Save this update as one commit ({len(written) + len(also_written)} files).")
        say(f"  Add it to {target}.")
        say(f"  Send {target} to GitHub or GitLab, which starts the site build.")
        say("  This does not create a pull request or merge request.")
        say()
        if not click.confirm("Update the main project now?", default=False):
            undo_unfinished_record()
            say("Stopped safely. Nothing was committed or sent to GitHub or GitLab.")
            return

        publish(git, name, target, message)
        say()
        say(f"Updated {target} and sent it to GitHub or GitLab.")
        say("The automated site build can now start.")
    finally:
        # Written however the run ended. A run that raised is the one
        # most worth reading afterwards, so the log is not conditional
        # on reaching the end.
        log_path = append_log(project, logged, started)
        newly_ignored = ignore_the_log(project)
        note = "  (added to .gitignore)" if newly_ignored else ""
        click.echo(f"log       {log_path.name}{note}")


def _template_checkout(project: pathlib.Path, remote: str) -> tuple[pathlib.Path, str]:
    """Where the template can be read from, and how it got there.

    The resolved remote is always fetched into prodockit's cache. A nearby
    directory called ``prodockit-template`` may be an old, edited, or otherwise
    unrelated checkout; silently preferring it can apply stale dependency pins
    to a current project. Maintainers who deliberately want a local checkout
    name it explicitly with ``--template-path``.

    The whole history is cloned rather than a shallow copy. Deriving a
    baseline by content walks the template's versions and reads the tree
    at each of them, so a shallow clone would answer "no version matches"
    for any project more than a commit or two behind - which is every
    project this is for.
    """
    from prodockit.template_sync import (
        cache_path_for,
        cache_root,
        ensure_template,
        git_runner,
    )

    path = cache_path_for(remote, cache_root())
    what = ensure_template(remote, path, git_runner(project))
    how = {
        "cloned": "fetched just now",
        "updated": "fetched, up to date",
        "offline": "cached copy - could not reach the host, so this may be behind",
    }[what]
    return path, how


@main.command("_record-template-release", hidden=True)
@click.option(
    "--project-root",
    type=click.Path(path_type=pathlib.Path, file_okay=False),
    default=pathlib.Path.cwd,
)
def _record_template_release(project_root: pathlib.Path) -> None:
    """Persist a pristine template's tag before bootstrap removes its history."""
    from prodockit.template_sync import (
        template_release,
        template_revision,
        write_stamp,
    )

    exact = template_revision(project_root)
    release = template_release(project_root, exact) if exact else None
    if not exact:
        raise click.ClickException("could not identify the cloned template revision")
    if not release:
        raise click.ClickException(
            "the cloned template has no reachable release tag for applied_release"
        )
    write_stamp(project_root, exact, release)


@main.command("template-sync")
@click.option(
    "-a",
    "--apply",
    "do_apply",
    is_flag=True,
    help="Make the reported changes on a separate branch and send it for review. "
    "On GitLab, also create the merge request. Without --apply, template-sync "
    "only previews the changes.",
)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    help="Show the template source, comparison details, and individual file paths.",
)
@click.option(
    "--push",
    is_flag=True,
    help="After asking, commit the update and send it directly to main so the site "
    "rebuilds. Use only if your project does not require a PR/MR. Needs --apply.",
)
@click.option(
    "--local-only",
    is_flag=True,
    help="Apply and stage the update locally without committing or sending it. "
    "For experienced Git users; needs --apply.",
)
@click.option(
    "--force",
    "force",
    multiple=True,
    metavar="FILE-PATH",
    help=(
        "Select one edited file for an applied diff and an explicit choice between "
        "overwriting it, saving the template version as FILE-PATH.new, or skipping it. "
        "The safe default is skip. Repeat --force FILE-PATH for another file."
    ),
)
@click.option(
    "--review-all",
    is_flag=True,
    help=(
        "Select every edited template file for interactive review. Each complete diff "
        "offers overwrite, .new, or skip; the safe default is skip. Needs --apply to "
        "make a decision."
    ),
)
@click.option(
    "--github",
    "github",
    is_flag=False,
    flag_value="",
    default=None,
    metavar="[OWNER/REPO]",
    help="Take the template from github.com - bare for the usual one.",
)
@click.option(
    "--surrey",
    "surrey",
    is_flag=False,
    flag_value="",
    default=None,
    metavar="[GROUP/REPO]",
    help="Take the template from gitlab.surrey.ac.uk - bare for the usual one.",
)
@click.option(
    "--template-path",
    "template_path",
    default=None,
    metavar="PATH",
    type=click.Path(exists=True, file_okay=False),
    help=(
        "Read the template from a checkout already on this machine, rather "
        "than working out where it lives. For developing this command, and "
        "for a machine that cannot reach the template's host."
    ),
)
@click.option(
    "--offline",
    is_flag=True,
    help=(
        "Use only the configured wheelhouse and validated native download cache for prerequisites."
    ),
)
@click.option(
    "--accept-prodockit",
    is_flag=True,
    help="Explicitly allow the exact Prodockit install, upgrade, or downgrade without prompting.",
)
@click.option(
    "--accept-adopt",
    is_flag=True,
    help="Explicitly allow Adopt to align and verify the supported toolchain without prompting.",
)
@click.option("--resume-version", default=None, hidden=True)
def template_sync(
    do_apply: bool,
    verbose: bool,
    push: bool,
    local_only: bool,
    force: tuple[str, ...],
    review_all: bool,
    github: str | None,
    surrey: str | None,
    template_path: str | None,
    offline: bool,
    accept_prodockit: bool,
    accept_adopt: bool,
    resume_version: str | None,
) -> None:
    """Check for and apply updates from the project's template.

    Your writing, figures, and bibliography are left alone. Without --apply,
    this only previews the changes. With --apply, it makes the changes on a
    separate branch and sends them for review without requiring Git commands.

    Use --verbose for technical details. Every run also keeps those details in
    .prodockit-template.log for troubleshooting.
    """
    from prodockit.template_sync import TemplateSyncError

    try:
        _run_template_sync(
            do_apply,
            verbose,
            push,
            local_only,
            force,
            github,
            surrey,
            template_path,
            offline,
            accept_prodockit,
            accept_adopt,
            resume_version,
            review_all,
        )
    except TemplateSyncError as error:
        click.echo(f"Error: {error}", err=True)
        sys.exit(1)


COMMAND_ALIASES = {
    "boot": "bootstrap",
    "source": "source-bundle",
}

# Registered rather than wrapped: one command object under two names, so
# they cannot take different options or drift in their help.
for _alias, _target in COMMAND_ALIASES.items():
    main.add_command(main.commands[_target], name=_alias)
