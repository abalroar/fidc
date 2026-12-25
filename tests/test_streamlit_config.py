from __future__ import annotations

from pathlib import Path

from streamlit import config


def test_clicks_do_not_force_a_full_garbage_collection() -> None:
    settings = (Path(__file__).resolve().parents[1] / ".streamlit/config.toml").read_text(encoding="utf-8")
    assert "\n[runner]\n" in settings and "\npostScriptGC = false\n" in settings
    # Opção oculta do Streamlit: se uma versão nova a renomear, o ajuste deixaria de valer em silêncio.
    assert "runner.postScriptGC" in config.get_config_options()
