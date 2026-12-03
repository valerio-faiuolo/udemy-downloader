"""Command line interface."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import requests
import typer
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table

from . import __version__
from .api import UdemyAPI, cache_file, load_cache, save_cache
from .assets import ResourceOptions, download_lecture_resources
from .auth import AuthOptions, UdemySession, auth_label, load_cookie_jar, make_session
from .drm import mp4decrypt_binary
from .errors import ApiError, AuthError, DrmError, UdlError
from .manifest import CourseManifest, Lecture, build_manifest
from .paths import default_wvd
from .report import CourseReport
from .setup_drm import setup as run_setup
from .urls import CourseRef, parse_course_url
from .utils import human_size, sanitize_filename
from .video import (
    VideoOptions,
    download_lecture,
    impersonate_targets,
    ytdlp_version,
)
from .video_index import VideoIndex, apply_hardlinks, scan_duplicate_groups

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    rich_markup_mode="rich",
    help="Scarica corsi Udemy a cui hai accesso, inclusi i video DRM Widevine.",
)
console = Console()
error_console = Console(stderr=True)


# --------------------------------------------------------------------- common


def _cache_dir() -> Path:
    root = os.environ.get("XDG_CACHE_HOME")
    base = Path(root) if root else Path.home() / ".cache"
    return base / "udl"


def _auth_options(
    browser: str | None,
    profile: str | None,
    cookies: Path | None,
) -> AuthOptions:
    return AuthOptions(
        browser=None if cookies else browser,
        profile=profile,
        cookies_file=cookies,
    )


def _cache_usable(cached: dict, session: UdemySession) -> bool:
    """A cache is reusable only if it was built with the same auth state."""
    source = cached.get("source")
    if source == "public":
        return not session.has_token
    if source == "subscriber":
        return session.has_token
    return False


def _load_course(
    ref: CourseRef,
    auth: AuthOptions,
    *,
    refresh: bool,
    allow_anonymous: bool,
) -> tuple[UdemySession, UdemyAPI, dict, list[dict], str]:
    session = make_session(ref.base_url, auth, allow_anonymous=allow_anonymous)
    api = UdemyAPI(session)

    # The cache is keyed by slug until the numeric id is known.
    slug_cache = _cache_dir() / f"{ref.host.replace(':', '_')}_{ref.slug}.json"
    if not refresh:
        cached = load_cache(slug_cache)
        if cached and _cache_usable(cached, session):
            return (
                session,
                api,
                cached["course"],
                cached["items"],
                cached.get("source", "cache"),
            )

    course = api.course(ref.slug)
    course_id = int(course["id"])
    cache_path = cache_file(_cache_dir(), ref.host, course_id)

    if not refresh:
        cached = load_cache(cache_path)
        if cached and _cache_usable(cached, session):
            return (
                session,
                api,
                cached["course"],
                cached["items"],
                cached.get("source", "cache"),
            )

    curriculum = api.curriculum(course_id)
    save_cache(slug_cache, course=course, items=curriculum.items, source=curriculum.source)
    save_cache(cache_path, course=course, items=curriculum.items, source=curriculum.source)
    return session, api, course, curriculum.items, curriculum.source


def _manifest_from(
    course: dict,
    items: list[dict],
    source: str,
    ref: CourseRef,
) -> CourseManifest:
    manifest = build_manifest(course, items, source=source)
    manifest.host = ref.host
    manifest.url = ref.url
    return manifest


def _print_manifest(manifest: CourseManifest) -> None:
    console.print()
    console.print(f"[bold]{manifest.title}[/]")
    console.print(
        f"[dim]{manifest.url} · {len(manifest.lectures)} elementi · "
        f"fonte curriculum: {manifest.source}[/]"
    )
    console.print()

    table = Table(show_header=True, header_style="bold cyan", expand=False)
    table.add_column("Sezione", style="dim", max_width=24)
    table.add_column("#", justify="right", width=5)
    table.add_column("Tipo", width=14)
    table.add_column("Titolo", ratio=1, overflow="fold")
    table.add_column("Extra", justify="right", width=8)

    for chapter in manifest.chapters:
        if not chapter.lectures:
            continue
        for lecture in chapter.lectures:
            kind = lecture.asset_type
            if lecture.is_video:
                kind = "DRM?" if lecture.drm_hint else "video"
            extra = f"+{len(lecture.supplementary)}" if lecture.supplementary else ""
            style = "yellow" if lecture.drm_hint else None
            table.add_row(
                chapter.title if lecture.index == 1 else "",
                str(lecture.index),
                kind,
                lecture.title,
                extra,
                style=style,
            )

    console.print(table)
    counts = manifest.counts
    console.print("[dim]Conteggio: " + ", ".join(f"{key}={value}" for key, value in sorted(counts.items())) + "[/]")
    console.print(
        "[dim]Nota: i video DRM vengono decifrati se è configurato un device "
        "Widevine (`udl drm-setup`); altrimenti vengono saltati e riportati.[/]"
    )


# --------------------------------------------------------------------- doctor


@app.command("version")
def version_command() -> None:
    """Stampa la versione di udl."""
    console.print(f"udl {__version__}")


@app.command()
def doctor(
    browser: str | None = typer.Option("brave", "--browser", "-b", help="Browser da cui leggere i cookie"),
    profile: str | None = typer.Option(None, "--profile", help="Profilo browser"),
    cookies: Path | None = typer.Option(None, "--cookies", help="File cookies.txt"),
) -> None:
    """Verifica dipendenze, cookie e sessione Udemy."""
    auth = _auth_options(browser, profile, cookies)
    table = Table(title="udl doctor", show_header=True)
    table.add_column("Controllo", style="cyan", no_wrap=True)
    table.add_column("Stato", no_wrap=True)
    table.add_column("Dettaglio")

    py_ok = sys.version_info >= (3, 11)
    table.add_row("Python", "OK" if py_ok else "ERR", sys.version.split()[0])

    version = ytdlp_version()
    table.add_row("yt-dlp", "OK" if version else "ERR", version or "non trovato")

    ffmpeg = shutil.which("ffmpeg")
    table.add_row("ffmpeg", "OK" if ffmpeg else "WARN", ffmpeg or "non trovato (sottotitoli/merge limitati)")

    targets = impersonate_targets()
    table.add_row(
        "impersonate",
        "OK" if any(target.startswith("Chrome") for target in targets) else "WARN",
        f"{len(targets)} target curl_cffi" if targets else "curl_cffi non disponibile",
    )

    session: UdemySession | None = None
    try:
        session = UdemySession("https://www.udemy.com", load_cookie_jar(auth))
        table.add_row(
            "cookie",
            "OK" if session.has_token else "WARN",
            auth_label(auth) + (" (access_token presente)" if session.has_token else " (access_token assente)"),
        )
        try:
            me = session.me()
            table.add_row(
                "sessione API",
                "OK",
                f"{me.get('display_name') or me.get('email') or 'utente'} (id {me.get('id', '?')})",
            )
        except (AuthError, ApiError) as exc:
            table.add_row("sessione API", "WARN", str(exc))
    except AuthError as exc:
        table.add_row("cookie", "ERR", str(exc))
    finally:
        if session:
            session.close()

    _doctor_drm(table)

    console.print(table)


def _doctor_drm(table: Table, wvd: Path | None = None) -> None:
    try:
        import pywidevine  # noqa: F401

        table.add_row("pywidevine", "OK", "modulo disponibile")
    except ImportError:
        table.add_row("pywidevine", "ERR", "non installato: esegui `uv sync`")

    try:
        binary = mp4decrypt_binary()
        table.add_row("mp4decrypt", "OK", binary)
    except DrmError as exc:
        table.add_row("mp4decrypt", "WARN", str(exc))

    device = (wvd or default_wvd()).expanduser()
    if not device.exists():
        table.add_row("device WVD", "WARN", f"assente: {device} (esegui `udl drm-setup`)")
        return
    try:
        from pywidevine.device import Device

        loaded = Device.load(device)
        table.add_row("device WVD", "OK", f"{device} (security {loaded.security_level})")
    except Exception as exc:
        table.add_row("device WVD", "ERR", f"{device}: {exc}")


@app.command("drm-setup")
def drm_setup_command(
    url: str | None = typer.Option(None, "--wvd-url", help="URL alternativo del device WVD"),
    force: bool = typer.Option(False, "--force", help="Riscarica anche se già presente"),
) -> None:
    """Scarica un CDM Widevine L3 e mp4decrypt per i video DRM."""
    console.print("[dim]Scarico device WVD e mp4decrypt...[/]")
    results = run_setup(url, force=force)
    failed = False
    for result in results:
        color = {"ok": "green", "skipped": "yellow"}.get(result.status, "red")
        location = f" → {result.path}" if result.path else ""
        console.print(f"[{color}]{result.kind}: {result.status}[/] {result.message}{location}")
        failed |= result.status == "failed"
    console.print()
    drm_table = Table(show_header=True, header_style="bold")
    drm_table.add_column("Controllo")
    drm_table.add_column("Stato")
    drm_table.add_column("Dettaglio")
    _doctor_drm(drm_table)
    console.print(drm_table)
    if failed:
        raise typer.Exit(1)


# ----------------------------------------------------------------------- list

@app.command("list")
def list_command(
    url: str = typer.Argument(..., help="URL del corso Udemy"),
    browser: str | None = typer.Option("brave", "--browser", "-b"),
    profile: str | None = typer.Option(None, "--profile"),
    cookies: Path | None = typer.Option(None, "--cookies"),
    refresh: bool = typer.Option(False, "--refresh", help="Ignora la cache locale"),
    as_json: bool = typer.Option(False, "--json", help="Stampa il manifest JSON"),
) -> None:
    """Elenca sezioni, lezioni e risorse del corso."""
    ref = parse_course_url(url)
    auth = _auth_options(browser, profile, cookies)
    session = None
    try:
        session, _api, course, items, source = _load_course(
            ref, auth, refresh=refresh, allow_anonymous=True
        )
        manifest = _manifest_from(course, items, source, ref)
        if as_json:
            console.print_json(json.dumps(manifest.to_dict(), ensure_ascii=False))
        else:
            if not session.has_token:
                console.print(
                    "[yellow]Nessun access_token: elenco pubblico. "
                    "Per scaricare un corso acquistato fai login nel browser.[/]"
                )
            _print_manifest(manifest)
    finally:
        if session:
            session.close()


# --------------------------------------------------------------------- course


@app.command("course")
def course_command(
    url: str = typer.Argument(..., help="URL del corso Udemy"),
    output: Path = typer.Option(Path("downloads"), "--output", "-o", help="Cartella di destinazione"),
    browser: str | None = typer.Option("brave", "--browser", "-b"),
    profile: str | None = typer.Option(None, "--profile"),
    cookies: Path | None = typer.Option(None, "--cookies", help="File cookies.txt"),
    quality: str = typer.Option("1080", "--quality", "-q", help="best oppure altezza massima (1080, 720, ...)"),
    subs: str = typer.Option("all", "--subs", help="Lingue sottotitoli per yt-dlp (all, en,it, ...)"),
    drm: bool = typer.Option(True, "--drm/--no-drm", help="Decifra i video DRM Widevine (CDM L3)"),
    wvd: Path | None = typer.Option(None, "--wvd", help="Device Widevine (.wvd) da usare"),
    keep_temp: bool = typer.Option(False, "--keep-temp", help="Conserva le tracce temporanee dei video DRM"),
    videos: bool = typer.Option(True, "--videos/--no-videos", help="Scarica i video"),
    resources: bool = typer.Option(True, "--resources/--no-resources", help="Scarica articoli, allegati, link, sottotitoli"),
    overwrite: bool = typer.Option(False, "--overwrite", help="Riscarica file esistenti"),
    limit: int | None = typer.Option(None, "--limit", help="Massimo numero di elementi da processare"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Mostra il piano senza scrivere file"),
    refresh: bool = typer.Option(False, "--refresh", help="Ignora la cache locale"),
    include_unpublished: bool = typer.Option(False, "--include-unpublished"),
    fragments: int = typer.Option(8, "--fragments", help="Frammenti HLS in parallelo"),
    impersonate: str = typer.Option("chrome", "--impersonate", help="Target curl_cffi (chrome, firefox, none)"),
    dedupe: str = typer.Option(
        "hardlink",
        "--dedupe",
        help="Duplicati video: hardlink (default), report oppure off",
    ),
) -> None:
    """Scarica un intero corso, inclusi i video DRM Widevine."""
    dedupe = dedupe.lower()
    if dedupe not in {"hardlink", "report", "off"}:
        raise typer.BadParameter("usa hardlink, report oppure off", param_hint="--dedupe")
    ref = parse_course_url(url)
    auth = _auth_options(browser, profile, cookies)
    session = None
    try:
        session, api, course, items, source = _load_course(
            ref, auth, refresh=refresh, allow_anonymous=False
        )
        manifest = _manifest_from(course, items, source, ref)
        if not session.has_token:
            raise AuthError("Serve il login Udemy: nessun access_token nei cookie.")

        if dry_run:
            _print_manifest(manifest)
            console.print("[yellow]--dry-run: nessun file verrà scritto.[/]")
            return

        course_dir = output / sanitize_filename(manifest.title, fallback=f"course-{manifest.course_id}")
        course_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = course_dir / "_manifest.json"
        manifest_path.write_text(
            json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        console.print(f"[bold]{manifest.title}[/]")
        console.print(f"[dim]Destinazione: {course_dir}[/]")
        console.print(f"[dim]Autenticazione: {auth_label(auth)}[/]")

        report = CourseReport(
            course_id=manifest.course_id,
            course_title=manifest.title,
            course_url=ref.url,
        )
        index: VideoIndex | None = None
        if dedupe != "off" and videos:
            index = VideoIndex(course_dir)
            if not index.loaded:
                backfilled = index.backfill(
                    manifest.video_lectures,
                    link=dedupe == "hardlink",
                )
                for group in backfilled:
                    report.add_duplicate_group(
                        group.canonical,
                        group.duplicates,
                        linked=group.linked,
                    )
                if backfilled:
                    total = sum(len(group.duplicates) for group in backfilled)
                    action = "collegati" if dedupe == "hardlink" else "rilevati"
                    console.print(
                        f"[yellow]{len(backfilled)} gruppi di video duplicati, "
                        f"{total} file {action}[/]"
                    )

        video_options = VideoOptions(
            auth=auth,
            quality=quality,
            subs=subs,
            overwrite=overwrite,
            impersonate=None if impersonate.lower() in {"none", "no", "off"} else impersonate,
            fragments=fragments,
            referer=ref.url,
            drm=drm,
            wvd=wvd.expanduser() if wvd else None,
            keep_temp=keep_temp,
            dedupe=dedupe,
        )
        resource_options = ResourceOptions(
            overwrite=overwrite,
            resources=resources,
            referer=ref.url,
        )

        processed = 0
        current_chapter = None
        for lecture in manifest.lectures:
            if limit is not None and processed >= limit:
                break
            if not lecture.is_published and not include_unpublished:
                console.print(f"[dim]skip unpublished: {lecture.title}[/]")
                continue
            processed += 1

            if lecture.chapter_title != current_chapter:
                current_chapter = lecture.chapter_title
                console.print()
                console.print(
                    f"[bold cyan]{lecture.chapter_index:02d} - {current_chapter}[/]"
                )

            label = lecture.asset_type if not lecture.is_video else "video"
            console.print(f"[bold]{lecture.index:03d}[/] {lecture.title} [dim]({label})[/]")

            if lecture.is_video and videos:
                result = _download_video_with_progress(
                    lecture,
                    course_dir,
                    video_options,
                    api=api,
                    session=session,
                    index=index,
                )
                report.add_video(lecture, result)
                _print_video_result(result)
            elif lecture.is_video and not videos:
                console.print("    [dim]video saltato (--no-videos)[/]")

            if resources:
                results, links = download_lecture_resources(
                    lecture,
                    course_dir,
                    api,
                    manifest.course_id,
                    options=resource_options,
                )
                for res in results:
                    report.add_resource(lecture, res)
                    if res.status == "failed":
                        console.print(f"    [red]ERR {res.kind}[/] {res.message}")
                report.add_links(lecture, links)

        report.finish()
        report.save(course_dir / "_report.json")
        report.save_links_markdown(course_dir / "links.md")
        _print_summary(report)

        if report.videos["failed"] or report.failed:
            raise typer.Exit(1)
    finally:
        if session:
            session.close()


def _download_video_with_progress(
    lecture: Lecture,
    course_dir: Path,
    options: VideoOptions,
    *,
    api: UdemyAPI,
    session: UdemySession,
    index: VideoIndex | None = None,
):
    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.percentage:>3.0f}%"),
        console=console,
        transient=True,
    )
    with progress:
        task = progress.add_task(f"{lecture.title[:60]}", total=100)
        result = download_lecture(
            lecture,
            course_dir,
            options,
            on_progress=lambda value: progress.update(task, completed=value),
            api=api,
            session=session,
            index=index,
        )
        progress.update(task, completed=100 if result.status in {"downloaded", "skipped"} else 0)
    return result


def _print_video_result(result) -> None:
    if result.status == "downloaded":
        console.print(f"    [green]OK[/] {result.path.name if result.path else ''}")
    elif result.status == "decrypted":
        console.print(f"    [green]DRM decifrato[/] {result.path.name if result.path else ''}")
    elif result.status == "skipped":
        console.print("    [dim]già presente[/]")
    elif result.status == "duplicate":
        canonical = f" → {result.canonical.name}" if result.canonical else ""
        console.print(f"    [yellow]DUPLICATO[/] hardlink{canonical}")
    elif result.status == "drm":
        console.print(f"    [yellow]DRM[/] {result.message or 'video protetto, saltato'}")
    else:
        console.print(f"    [red]ERR[/] {result.message}")


def _print_summary(report: CourseReport) -> None:
    console.print()
    table = Table(title="Riepilogo", show_header=True)
    table.add_column("Categoria", style="cyan")
    table.add_column("Esito")
    table.add_column("Numero", justify="right")

    for status, count in report.videos.items():
        table.add_row("video", status, str(count))
    for kind, statuses in sorted(report.resources.items()):
        for status, count in statuses.items():
            if count:
                table.add_row(kind, status, str(count))
    console.print(table)

    if report.duplicates:
        console.print(
            f"[yellow]{len(report.duplicates)} voci duplicate rilevate[/] "
            "(dettagli in _report.json)"
        )

    if report.drm_decrypted:
        console.print(f"[green]{len(report.drm_decrypted)} video DRM decifrati.[/]")
    if report.drm_lectures:
        console.print(
            f"[yellow]{len(report.drm_lectures)} video protetti da DRM non sono stati scaricati.[/]"
        )
        for entry in report.drm_lectures[:20]:
            console.print(f"  [dim]{entry['chapter']} / {entry['title']}[/]")
        if len(report.drm_lectures) > 20:
            console.print("  [dim]... vedi _report.json[/]")

    if report.failed:
        console.print(f"[red]{len(report.failed)} errori.[/] Dettagli in _report.json.")


# ------------------------------------------------------------ verify duplicates


@app.command("verify-duplicates")
def verify_duplicates_command(
    course_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        resolve_path=True,
        help="Cartella di un corso già scaricato",
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Sostituisci ogni duplicato con un hardlink al primo file",
    ),
) -> None:
    """Trova video identici con nomi diversi confrontando dimensione e SHA-256."""
    groups = scan_duplicate_groups(course_dir)
    if not groups:
        console.print("[green]Nessun video duplicato trovato.[/]")
        return

    table = Table(title="Video duplicati", show_header=True)
    table.add_column("Gruppo", style="cyan", no_wrap=True)
    table.add_column("Dimensione", justify="right", no_wrap=True)
    table.add_column("File")
    for index, group in enumerate(groups, start=1):
        files = "\n".join(_display_path(path, course_dir) for path in group.paths)
        table.add_row(str(index), human_size(group.size), files)
    console.print(table)

    if apply:
        linked = apply_hardlinks(groups)
        console.print(f"[green]{linked} file collegati con hardlink.[/]")
    else:
        console.print("[dim]Usa --apply per sostituire i duplicati con hardlink.[/]")


def _display_path(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


# ----------------------------------------------------------------------- main


def _describe(exc: requests.RequestException) -> str:
    if isinstance(exc, requests.Timeout):
        return "timeout di rete verso Udemy (server lento o connessione instabile)"
    if isinstance(exc, requests.ConnectionError):
        return "errore di connessione verso Udemy"
    return str(exc)


def main() -> None:
    try:
        app()
    except requests.Timeout as exc:
        error_console.print(f"[red]Errore:[/] {_describe(exc)}. Riprova.", soft_wrap=True)
        raise SystemExit(2) from None
    except requests.RequestException as exc:
        error_console.print(f"[red]Errore:[/] {_describe(exc)}", soft_wrap=True)
        raise SystemExit(2) from None
    except (AuthError, ApiError, UdlError) as exc:
        error_console.print(f"[red]Errore:[/] {exc}", soft_wrap=True)
        raise SystemExit(2) from exc
    except KeyboardInterrupt:
        error_console.print("[yellow]Interrotto.[/]")
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
