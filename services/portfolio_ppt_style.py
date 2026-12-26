"""Visual contract for the portfolio PowerPoint, expressed in points."""

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class PortfolioPptStyle:
    width: float = 960
    height: float = 540
    margin: float = 30
    title_top: float = 17
    title_size: float = 18
    context_top: float = 46
    reading_top: float = 68
    reading_size: float = 11
    context_size: float = 11
    content_top: float = 98
    content_bottom: float = 478
    footer_top: float = 504
    footer_size: float = 9
    font: str = "Calibri"
    text: str = "262626"
    ink: str = "000512"
    stripe: str = "F2F2F2"
    muted: str = "595959"
    orange: str = "EC7000"
    grid: str = "E6E6E6"
    white: str = "FFFFFF"
    good: str = "277928"
    bad: str = "C00000"
    table_size: float = 11
    table_min_size: float = 10
    section_size: float = 11
    chart_size: float = 11
    chart_series_limit: int = 4
    month_columns: int = 13
    gap: float = 24
    line_width: float = 1.6
    frame: str = "BFBFBF"
    title_font: str = ""
    source_font: str = ""

    @property
    def content_width(self) -> float:
        return self.width - self.margin * 2


# A machine without the licensed faces can silently substitute a serif font.
# Enable the family for the whole deck only when installed for its recipients.
ITAU_STYLE = PortfolioPptStyle(font="Itau Display Pro", title_font="Itau Display Pro XBold",
                               source_font="Itau Display Pro Light")
DEFAULT_STYLE = ITAU_STYLE if os.environ.get("FIDC_PPT_ITAU") == "1" else PortfolioPptStyle()

# These keys identify series, rather than their position in a particular chart.
# Green and red belong to documented financial comparisons, never to series.
SERIES_COLORS = {
    # Itaú BBA palette: vivid orange, black and greys.
    "returns:0": "000512", "returns:1": "EC7000", "returns:2": "777777", "returns:3": "ADADAD",
    "pl_senior": "000512", "pl_mezzanino": "878787", "pl_subordinada_strict": "EC7000",
    "pl_subordinada_mezz_ex360": "EC7000",
    "subordinacao_total_ex360_pct": "EC7000", "subordinacao_pct": "000512",
    "npl_1_90_pct": "000512", "npl_91_360_pct": "EC7000",
    "npl_over30_ex360_pct": "EC7000", "npl_over90_ex360_pct": "000512",
    "npl_over30_pl_pct": "EC7000", "npl_over90_pl_pct": "000512",
    "npl_over30_pct": "EC7000", "npl_over90_pct": "000512",
    "inadimplencia_pct": "000512", "provisao_pct_direitos": "EC7000",
    "cobertura_pct": "595959", "pdd_npl_over90_ex360_pct": "878787",
    "carteira_ex360": "878787", "pl_total": "000512", "duration_months": "595959",
    "roll_61_90_m3_pct": "000512", "roll_91_120_m4_pct": "595959",
    "roll_121_150_m5_pct": "878787", "roll_151_180_m6_pct": "EC7000",
    "Até 30d": "C4C4C4", "31–90d": "878787", "91–180d": "595959", "181–360d": "000512", "> 360d": "EC7000",
    "inadimplencia_pct_legacy": "EC7000", "over_1_pct": "EC7000", "over_30_pct": "000512",
    "over_60_pct": "595959", "over_90_pct": "878787", "over_180_pct": "ACACAC", "over_360_pct": "C4C4C4",
    "pdd_pct": "878787", "cobertura_pdd_over90_pct": "595959",
}


def series_color(key: str, style: PortfolioPptStyle = DEFAULT_STYLE) -> str:
    """Stable neutral shades for other series, including different share classes."""
    if key in SERIES_COLORS:
        return SERIES_COLORS[key]
    metric = key.rsplit(":", 1)[-1]
    if metric in SERIES_COLORS:
        return SERIES_COLORS[metric]
    shades = (style.text, style.muted, "878787", "ACACAC")
    return shades[sum((index + 1) * ord(char) for index, char in enumerate(key)) % len(shades)]
