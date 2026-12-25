"""Document properties shared by the native portfolio and industry decks."""
from datetime import datetime, timezone


def prepare_presentation(deck, *, title: str, author: str, subject: str):
    """Keep the actual dimensions. Discard printer, thumbnail and template author."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT

    if 9 * deck.slide_width == 16 * deck.slide_height:
        deck._element.sldSz.set("type", "screen16x9")
    package = deck.part.package
    for rel in list(package._rels.values()):
        if rel.reltype in {RT.THUMBNAIL, RT.EXTENDED_PROPERTIES}:
            package.drop_rel(rel.rId)
    for rel in list(deck.part.rels.values()):
        if rel.reltype == RT.PRINTER_SETTINGS:
            deck.part.drop_rel(rel.rId)
    properties = deck.core_properties
    properties.author = properties.last_modified_by = author
    properties.comments = ""
    properties.created = properties.modified = datetime.now(timezone.utc).replace(tzinfo=None)
    properties.title = title[:255]
    properties.subject = subject
