"""Stage a portable deck. SPICE resolves nested includes relative to the including file."""

import re
from collections.abc import Iterable
from pathlib import Path

_DEFAULT_MODELS = Path(__file__).resolve().parents[3] / "models"
_DIRECTIVE = re.compile(
    r"""^\s*\.(include|inc|lib)\s+("[^"]+"|'[^']+'|[^\s;$]+)(.*)$""", re.IGNORECASE
)


def stage_netlist(
    source: Path, out: Path, search_paths: Iterable[Path] | None
) -> tuple[Path, list[str]]:
    """Copy once per resolved path, disambiguating equal basenames and cutting cycles."""
    roots = [Path(p).resolve() for p in search_paths or ()] + [_DEFAULT_MODELS]
    models = out / "_models"
    targets = {source: out / source.name}
    active: set[Path] = set()
    missing = []

    def copy(path: Path) -> None:
        active.add(path)
        lines = path.read_bytes().decode("utf-8", "surrogateescape").splitlines(keepends=True)
        # A section header (.lib TT ... .endl) is not an external file reference.
        sections = any(re.match(r"^\s*\.endl\b", line, re.IGNORECASE) for line in lines)
        for i, line in enumerate(lines):
            match = _DIRECTIVE.match(line)
            if not match:
                continue
            verb, token, rest = match.groups()
            if (
                verb.lower() == "lib"
                and sections
                and not rest.strip().split(";")[0].split("$")[0].strip()
                and token[0] not in "\"'"
                and not Path(token).suffix
            ):
                continue
            name = token.strip("\"'")
            dependency = next(
                (
                    (base / name).resolve()
                    for base in [path.parent, *roots]
                    if (base / name).is_file()
                ),
                None,
            )
            if dependency is None:
                missing.append(f"{path.name}:{i + 1}: {name}")
                continue
            if dependency in active:
                lines[i] = f"* Recursive include omitted: {dependency.name}\n"
                continue
            if dependency not in targets:
                models.mkdir(exist_ok=True)
                dest = models / dependency.name
                index = 1
                while dest in targets.values():
                    dest = models / f"{dependency.stem}_{index}{dependency.suffix}"
                    index += 1
                targets[dependency] = dest
                copy(dependency)
            local = targets[dependency].relative_to(targets[path].parent).as_posix()
            lines[i] = line[: match.start(2)] + f'"{local}"' + line[match.end(2) :]
        targets[path].write_bytes("".join(lines).encode("utf-8", "surrogateescape"))
        active.remove(path)

    copy(source)
    return targets[source], missing


def ltspice_wrapper(deck: Path) -> Path:
    """LTspice parses an included title line as a device unless it is a comment."""
    data = deck.read_bytes()
    if not data.lstrip().startswith(b"*"):
        title_safe = deck.with_name(f"{deck.stem}_include.cir")
        title_safe.write_bytes(b"* " + data)
        deck = title_safe
    wrapper = deck.with_name(f"{deck.stem}_ltspice.cir")
    wrapper.write_text(
        f'* PowerPilot LTspice\n.options plotwinsize=0\n.include "{deck.name}"\n.end\n',
        encoding="utf-8",
    )
    return wrapper
