"""Baut beschaffung-kicad.zip für KiCad: Plugin and Content Manager > 'Aus Datei installieren'."""
import json
import struct
import zipfile
import zlib
from pathlib import Path

W = Path(__file__).parent


def icon(n: int) -> bytes:
    """Kleines Tabellensymbol als PNG: Kopfzeile dunkel, bester Preis grün."""
    def farbe(x, y):
        x, y = x * 24 // n, y * 24 // n
        if not (2 <= x < 22 and 3 <= y < 21):
            return (0, 0, 0, 0)
        if x in (2, 21, 8, 15) or y in (3, 20, 14) or y < 8:
            return (31, 58, 95, 255)
        return (112, 173, 71, 255) if 8 < x < 15 and y > 14 else (255, 255, 255, 255)
    roh = b"".join(b"\0" + b"".join(bytes(farbe(x, y)) for x in range(n)) for y in range(n))
    teil = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + teil(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0)) + teil(b"IDAT", zlib.compress(roh)) + teil(b"IEND", b"")


META = {"$schema": "https://go.kicad.org/pcm/schemas/v1", "name": "Preise vergleichen",
        "description": "Stückpreise je Anbieter und Stückzahl, Beschaffungsantrag",
        "description_full": "Vergleicht Leiterplattenpreise aus KiCad heraus und erzeugt Preistabelle und Beschaffungsantrag. Bestellt nichts.",
        "identifier": "de.beschaffung.leiterplatten", "type": "plugin", "author": {"name": "Beschaffung", "contact": {}},
        "license": "MIT", "resources": {}, "versions": [{"version": "1.0.0", "status": "testing", "kicad_version": "7.0"}]}


def baue(ziel: Path = W / "beschaffung-kicad.zip") -> Path:
    with zipfile.ZipFile(ziel, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("metadata.json", json.dumps(META, ensure_ascii=False, indent=2))
        z.writestr("resources/icon.png", icon(64))
        z.writestr("plugins/icon.png", icon(24))
        z.write(W / "konfig.yaml", "plugins/konfig.yaml")
        for f in sorted((W / "kicad_plugin").glob("*.py")):
            z.write(f, f"plugins/{f.name}")
        for f in sorted((W / "beschaffung").glob("*.py")):
            z.write(f, f"plugins/beschaffung/{f.name}")
        z.write(W / "beschaffung/seite.html", "plugins/beschaffung/seite.html")
    return ziel


if __name__ == "__main__":
    print(baue())
