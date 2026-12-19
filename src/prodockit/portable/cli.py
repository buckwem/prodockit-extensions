# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Dispatch site commands according to the project and CLI options."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any, TypeVar

import click

from prodockit.branding import SETTINGS, apply_branding_assets, resolve_branding
from prodockit.portable import PortableError
from prodockit.project_config import ProjectConfig, load_project_config
from prodockit.settings import EXTRA_SETTING_BY_KEY

F = TypeVar("F", bound=Callable[..., Any])


def configured_portable(ctx: click.Context, config_file: str) -> bool:
    flags = ctx.find_root().obj
    if flags.get("ordinary") or flags.get("portable") or not Path(config_file).is_file():
        return False
    mode = load_project_config(config_file).extra.get("pdk_build_mode", "ordinary")
    EXTRA_SETTING_BY_KEY["pdk_build_mode"].validate(mode)
    return isinstance(mode, str) and mode == "portable"


def _prepare_ordinary_branding(config: ProjectConfig) -> None:
    if SETTINGS not in config.extra:
        return
    from prodockit.zensical_macros import _get_repo_url

    branding = resolve_branding(config.project, _get_repo_url(cwd=config.root))
    if branding is not None:
        apply_branding_assets(config.docs_dir, branding)


def register_commands(group: click.Group) -> None:
    def config_option(function: F) -> F:
        return click.option(
            "--config-file",
            "-f",
            default="zensical.toml",
            type=click.Path(exists=True, dir_okay=False),
        )(function)

    def pandoc_option(function: F) -> F:
        return click.option(
            "--pandoc",
            type=click.Path(exists=True, dir_okay=False, path_type=Path),
            help="Explicit Pandoc for portable bibliography preparation.",
        )(function)

    def portable(ctx: click.Context) -> bool:
        return bool(ctx.find_root().obj.get("portable"))

    def require_portable(ctx: click.Context) -> None:
        if not portable(ctx):
            raise click.UsageError("use pdk --portable (or pdk -p) for this experimental command")

    @group.command("prepare")
    @config_option
    @pandoc_option
    @click.pass_context
    def prepare(ctx: click.Context, config_file: str, pandoc: Path | None) -> None:
        """Prepare an isolated source generation without building it."""
        require_portable(ctx)
        from prodockit.portable.project import prepare as prepare_project

        try:
            result = prepare_project(config_file, pandoc=pandoc)
        except click.exceptions.Exit:
            raise
        except (ValueError, OSError, RuntimeError) as error:
            raise click.ClickException(str(error)) from error
        click.echo(f"Prepared configuration: {result.config}")
        click.echo(f"Manifest: {result.manifest}")

    @group.command("build")
    @config_option
    @pandoc_option
    @click.option("--clean", "-c", is_flag=True)
    @click.option("--strict", "-s", is_flag=True)
    @click.pass_context
    def build(
        ctx: click.Context, config_file: str, pandoc: Path | None, clean: bool, strict: bool
    ) -> None:
        """Build normally, or prepare and validate with --portable/-p."""
        from prodockit.portable.project import _BUILD_RECEIPT, _environment, command, workspace_lock
        from prodockit.portable.project import build as build_project

        try:
            default_portable = configured_portable(ctx, config_file)
            if portable(ctx) or default_portable:
                result = build_project(
                    config_file, pandoc=pandoc, clean=clean, publish=default_portable,
                )
                if default_portable:
                    click.echo(f"Published site: {load_project_config(config_file).site_dir}")
                click.echo(f"Portable site: {result.site}")
                click.echo(f"Manifest: {result.manifest}")
            else:
                if pandoc is not None:
                    raise PortableError("--pandoc applies only to --portable preparation")
                config = load_project_config(config_file)
                _prepare_ordinary_branding(config)
                options = (["--clean"] if clean else []) + (["--strict"] if strict else [])
                lock = (
                    workspace_lock(config)
                    if config.extra.get("pdk_build_mode") == "portable"
                    else nullcontext()
                )
                with lock:
                    (config.site_dir / _BUILD_RECEIPT).unlink(missing_ok=True)
                    ordinary_build = subprocess.run(
                        command(config.path, "build", *options), cwd=config.root,
                        env=_environment(config.path), check=False,
                    )
                ctx.exit(ordinary_build.returncode)
        except click.exceptions.Exit:
            raise
        except (ValueError, OSError, RuntimeError) as error:
            raise click.ClickException(str(error)) from error

    @group.command("serve")
    @config_option
    @pandoc_option
    @click.option("--dev-addr", "-a", default="127.0.0.1:8000")
    @click.pass_context
    def serve(ctx: click.Context, config_file: str, pandoc: Path | None, dev_addr: str) -> None:
        """Preview normally, or supervise prepared generations with --portable."""
        from prodockit.portable.project import _environment, _stop, command
        from prodockit.portable.project import serve as serve_project

        try:
            default_portable = configured_portable(ctx, config_file)
            if portable(ctx) or default_portable:
                serve_project(
                    config_file, pandoc=pandoc, address=dev_addr, report=click.echo,
                    managed_pandoc=default_portable,
                )
            else:
                if pandoc is not None:
                    raise PortableError("--pandoc applies only to --portable preparation")
                config = load_project_config(config_file)
                _prepare_ordinary_branding(config)
                process = subprocess.Popen(
                    command(config.path, "serve", "--dev-addr", dev_addr), cwd=config.root,
                    env=_environment(config.path),
                )
                try:
                    ctx.exit(process.wait())
                finally:
                    _stop(process)
        except KeyboardInterrupt:
            pass
        except click.exceptions.Exit:
            raise
        except (ValueError, OSError, RuntimeError) as error:
            raise click.ClickException(str(error)) from error

    @group.command("validate")
    @click.option(
        "--manifest", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path)
    )
    @click.pass_context
    def validate(ctx: click.Context, manifest: Path) -> None:
        """Validate an explicitly selected portable generation and its inputs."""
        require_portable(ctx)
        from prodockit.portable.project import Prepared
        from prodockit.portable.project import validate as validate_project

        root = manifest.resolve().parent
        try:
            validate_project(Prepared(root / "zensical.toml", manifest.resolve(), root / "site"))
        except (ValueError, OSError, RuntimeError) as error:
            raise click.ClickException(str(error)) from error
        click.echo("Portable output and original inputs validated.")
