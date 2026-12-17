# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Provider boundary for explicit project-local PDF runtime preparation."""

from __future__ import annotations

import os
import platform
import sys
import sysconfig
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Protocol

from prodockit.pdf.runtime_config import (
    COMPONENTS,
    ComponentPolicy,
    PdfRuntimeConfig,
    load_pdf_runtime_config,
)
from prodockit.pdf.runtime_store import ArtifactDescriptor, PreparationResult, RuntimeStore


class RuntimeProviderUnavailableError(RuntimeError):
    """An explicitly requested component has no qualified provider yet."""


@dataclass(frozen=True)
class RuntimeEnvironment:
    """Stable compatibility identity passed to every artifact provider."""

    system: str
    architecture: str
    python_implementation: str
    python_version: str
    native_abi_version: str | None = None

    @property
    def identity(self) -> str:
        return ":".join(
            (
                self.system,
                self.architecture,
                self.python_implementation,
                self.python_version,
            )
        )


class RuntimeProvider(Protocol):
    """Resolve, acquire and smoke-test one approved component artifact."""

    def resolve(
        self, policy: ComponentPolicy, environment: RuntimeEnvironment
    ) -> ArtifactDescriptor: ...

    def acquire(self, descriptor: ArtifactDescriptor, destination: Path) -> None: ...

    def probe(self, descriptor: ArtifactDescriptor, runtime: Path) -> None: ...


def current_runtime_environment() -> RuntimeEnvironment:
    system = platform.system().lower() or sys.platform.lower()
    architecture = platform.machine().lower() or "unknown"
    # Windows on Arm can report the host architecture to emulated x64 Python.
    if system == "windows" and sysconfig.get_platform() == "win-amd64":
        architecture = "amd64"
    native_abi_version = None
    if system == "darwin":
        native_abi_version = platform.mac_ver()[0] or None
    elif system == "linux":
        try:
            libc = os.confstr("CS_GNU_LIBC_VERSION")
        except (OSError, ValueError):
            libc = None
        if libc and libc.startswith("glibc "):
            native_abi_version = libc.removeprefix("glibc ")
    return RuntimeEnvironment(
        system=system,
        architecture=architecture,
        python_implementation=platform.python_implementation().lower(),
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}",
        native_abi_version=native_abi_version,
    )


def default_runtime_providers(
    environment: RuntimeEnvironment,
) -> Mapping[str, RuntimeProvider]:
    """Return only providers qualified for this release and host family."""

    from prodockit.pdf.font_runtime import FontProvider
    from prodockit.pdf.mathjax_runtime import MathJaxProvider
    from prodockit.pdf.mermaid_runtime import MermaidProvider
    from prodockit.pdf.pandoc_runtime import PandocProvider

    providers: dict[str, RuntimeProvider] = {
        "fonts": FontProvider(),
        "mathjax": MathJaxProvider(),
        "mermaid": MermaidProvider(),
        "pandoc": PandocProvider(),
    }
    from prodockit.pdf.weasyprint_runtime import (
        WindowsWeasyPrintProvider,
        unix_weasyprint_provider,
    )

    if environment.system == "windows":
        providers["weasyprint"] = WindowsWeasyPrintProvider()
    elif (provider := unix_weasyprint_provider(environment)) is not None:
        providers["weasyprint"] = provider
    return providers


def normalise_requested_components(requested: Sequence[str]) -> tuple[str, ...]:
    """Expand ``all`` and remove duplicates while retaining canonical order."""

    lowered = tuple(component.lower() for component in requested)
    unknown = sorted(set(lowered) - {*COMPONENTS, "all"})
    if unknown:
        raise RuntimeProviderUnavailableError(
            "unknown PDF runtime component(s): " + ", ".join(unknown)
        )
    selected = set(COMPONENTS if "all" in lowered else lowered)
    return tuple(component for component in COMPONENTS if component in selected)


def prepare_runtime_components(
    config_file: str | Path,
    requested: Sequence[str],
    *,
    providers: Mapping[str, RuntimeProvider] | None = None,
    environment: RuntimeEnvironment | None = None,
) -> tuple[PreparationResult, ...]:
    """Prepare requested components and exit without building a site or PDF."""

    selected = normalise_requested_components(requested)
    if not selected:
        return ()
    runtime_environment = environment or current_runtime_environment()
    available = (
        default_runtime_providers(runtime_environment)
        if providers is None
        else providers
    )
    explicit = {component.lower() for component in requested} - {"all"}
    if any(component.lower() == "all" for component in requested):
        selected = tuple(
            component
            for component in selected
            if component in available or component in explicit
        )
    missing = [component for component in selected if component not in available]
    if missing:
        joined = ", ".join(missing)
        raise RuntimeProviderUnavailableError(
            f"{joined} preparation is not available in this release; "
            "the existing PDF runtime remains unchanged"
        )
    if not selected:
        return ()
    config: PdfRuntimeConfig = load_pdf_runtime_config(config_file)
    store = RuntimeStore(config.project_root)
    results: list[PreparationResult] = []
    for component in selected:
        provider = available.get(component)
        if provider is None:  # pragma: no cover - guarded by the preflight above
            raise AssertionError("provider preflight disagrees with provider lookup")
        descriptor = provider.resolve(config.policy_for(component), runtime_environment)
        if descriptor.component != component:
            raise RuntimeProviderUnavailableError(
                f"the {component} provider resolved an artifact for {descriptor.component}"
            )
        if descriptor.environment_identity != runtime_environment.identity:
            raise RuntimeProviderUnavailableError(
                f"the {component} provider returned incompatible environment identity "
                f"{descriptor.environment_identity!r}"
            )
        if component == "mathjax" and providers is None:
            from prodockit.pdf.mathjax_runtime import MathJaxProvider
            from prodockit.pdf.node_runtime import prepare_node

            node = prepare_node(store, runtime_environment)
            provider = MathJaxProvider(node=str(node))
        results.append(
            store.prepare(
                descriptor,
                acquire=partial(provider.acquire, descriptor),
                probe=partial(provider.probe, descriptor),
            )
        )
    return tuple(results)


def standalone_weasyprint_available(environment: RuntimeEnvironment | None = None) -> bool:
    from prodockit.pdf.weasyprint_runtime import unix_weasyprint_provider

    selected = environment or current_runtime_environment()
    return selected.system == "windows" or unix_weasyprint_provider(selected) is not None


def prepare_windows_weasyprint_runtime(
    config_file: str | Path,
    *,
    providers: Mapping[str, RuntimeProvider] | None = None,
    environment: RuntimeEnvironment | None = None,
) -> PreparationResult | None:
    """Prepare the release bundle when one is published for the current host."""

    runtime_environment = environment or current_runtime_environment()
    if not standalone_weasyprint_available(runtime_environment):
        return None
    prepared = prepare_runtime_components(
        config_file,
        ("weasyprint",),
        providers=providers,
        environment=runtime_environment,
    )
    return prepared[0]


def prepare_pandoc_runtime(
    config_file: str | Path,
    *,
    providers: Mapping[str, RuntimeProvider] | None = None,
    environment: RuntimeEnvironment | None = None,
) -> PreparationResult:
    """Prepare the single Pandoc runtime shared by PDF and bibliography."""

    prepared = prepare_runtime_components(
        config_file,
        ("pandoc",),
        providers=providers,
        environment=environment,
    )
    return prepared[0]


def prepare_font_runtime(
    config_file: str | Path,
    *,
    providers: Mapping[str, RuntimeProvider] | None = None,
    environment: RuntimeEnvironment | None = None,
) -> PreparationResult:
    """Prepare the pinned project-local PDF font files."""

    prepared = prepare_runtime_components(
        config_file,
        ("fonts",),
        providers=providers,
        environment=environment,
    )
    return prepared[0]


__all__ = [
    "RuntimeEnvironment",
    "RuntimeProvider",
    "RuntimeProviderUnavailableError",
    "current_runtime_environment",
    "default_runtime_providers",
    "normalise_requested_components",
    "prepare_font_runtime",
    "prepare_pandoc_runtime",
    "prepare_runtime_components",
    "prepare_windows_weasyprint_runtime",
]
