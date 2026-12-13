"""Écrit l'énumération `ScreenId` depuis `ecrans.yaml`. Commande : `uv run python scripts/genere_ecrans.py`."""

from popote_api.ia.outils.ecrans import SCREEN_IDS_PATH, load_catalogue, render_screen_ids

if __name__ == "__main__":
    SCREEN_IDS_PATH.write_text(render_screen_ids(load_catalogue()), encoding="utf-8", newline="\n")
    print(f"{SCREEN_IDS_PATH.name} écrit.")
