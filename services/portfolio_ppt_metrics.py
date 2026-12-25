"""Estimated text width in Calibri, for fitting titles, legends and columns.

The export runs on servers without Calibri, so the widths (hundredths of an
em) are kept here instead of measured from the font file.
"""
from __future__ import annotations

_REGULAR = {
    22: "'",
    23: ' ilí',
    24: 'j',
    25: ',.IÍ·',
    27: ':;',
    29: '`',
    30: '()f',
    31: '-[]{}',
    32: 'J',
    33: '!',
    34: 't°',
    35: 'r',
    39: '/\\s',
    40: '"zª',
    42: 'Lcçº',
    43: 'x',
    45: 'vy',
    46: '?FSk|',
    47: 'Zg',
    48: 'aáàâã',
    49: 'ETYÉÊ',
    50: '#*+<=>^_e~éê–≥≤§',
    51: '$0123456789',
    52: 'KPXbdhnpquúü',
    53: 'CoóôõÇ',
    54: 'BR',
    57: 'V',
    58: 'AÁÀÂÃ',
    62: 'DH',
    63: 'G',
    64: 'UÚÜ',
    65: 'N',
    66: 'OÓÔÕ',
    67: 'Q',
    68: '&',
    72: '%w',
    80: 'm',
    86: 'M',
    89: '@W',
    90: '—→',
}
_BOLD = {
    23: " '",
    25: 'ilí',
    26: ',j',
    27: '.IÍ·',
    28: ':;',
    30: '`',
    31: '()-',
    32: '[]f',
    33: '!J',
    34: '{}°',
    35: 't',
    36: 'r',
    40: 'sz',
    42: 'Lcçª',
    43: '/\\',
    44: '"º',
    46: '?Fx',
    47: 'Sgvy',
    48: 'Zk|',
    49: 'EaáàâãÉÊ',
    50: '#*+<=>T^_e~éê–≥≤§',
    51: '$0123456789',
    52: 'Y',
    53: 'CPÇ',
    54: 'bdhnopquóôõúü',
    55: 'KX',
    56: 'BR',
    59: 'V',
    61: 'AÁÀÂÃ',
    63: 'DH',
    64: 'G',
    65: 'UÚÜ',
    66: 'N',
    68: 'OÓÔÕ',
    69: 'Q',
    70: '&',
    73: '%',
    74: 'w',
    81: 'm',
    87: 'M',
    90: '@—→',
    91: 'W',
}
_WIDTHS = {bold: {char: width / 100 for width, chars in table.items() for char in chars}
           for bold, table in ((False, _REGULAR), (True, _BOLD))}
#: Characters outside the table (rare symbols) count as a wide letter.
_OTHER = .62


def text_width(text: object, size: float, *, bold: bool = False) -> float:
    """Width in points of one line of text."""
    widths = _WIDTHS[bold]
    return size * sum(widths.get(char, _OTHER) for char in str(text))


def largest_size(texts, width: float, sizes, *, bold: bool = False) -> float:
    """First of ``sizes`` (largest to smallest) at which every text fits."""
    widest = max((text_width(text, 1, bold=bold) for text in texts), default=0)
    return next((size for size in sizes if widest * size <= width), sizes[-1])
