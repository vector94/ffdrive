"""Office files that link to things outside them: a picture to load while drawing, and a hyperlink."""

import zipfile

from pptx import Presentation
from pptx.util import Inches


LINKED = "http://example.invalid/chart.png"  # a picture the file only links to, which LibreOffice would fetch
CLICKED = "https://example.invalid/site"  # a hyperlink, only followed when clicked


def rewritten(src, dest, part: str, change) -> None:
    """A copy of a zip file with one part changed."""
    with zipfile.ZipFile(src) as source, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as copy:
        for item in source.infolist():
            data = source.read(item)
            copy.writestr(item, change(data) if item.filename == part else data)


def linked_docx(documents, dest):
    rels = (f'<Relationship Id="rIdLinked" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            f'image" Target="{LINKED}" TargetMode="External"/><Relationship Id="rIdClicked" Type="http://schemas.'
            f'openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="{CLICKED}" TargetMode="External"/>')
    rewritten(documents.files[".docx"], dest, "word/_rels/document.xml.rels",
              lambda xml: xml.replace(b"</Relationships>", rels.encode() + b"</Relationships>"))
    return dest


def linked_odt(documents, dest):
    frame = (f'<draw:frame draw:name="linked" svg:width="2cm" svg:height="2cm"><draw:image xlink:href="{LINKED}" '
             f'xlink:type="simple" xlink:show="embed" xlink:actuate="onLoad"/></draw:frame>'
             f'<text:a xlink:type="simple" xlink:href="{CLICKED}">our site</text:a>')
    rewritten(documents.files[".odt"], dest, "content.xml", lambda xml: xml.replace(b"</text:p>", frame.encode() + b"</text:p>", 1))
    return dest


def parts(path) -> bytes:
    with zipfile.ZipFile(path) as archive:
        return b"".join(archive.read(name) for name in archive.namelist() if name.endswith((".xml", ".rels")))


def linked_deck(path, url):
    """A deck whose one picture is linked from `url` instead of being kept in the deck, with a hyperlink too."""
    from PIL import Image
    from pptx.opc.constants import RELATIONSHIP_TYPE
    from pptx.oxml.ns import qn

    Image.new("RGB", (32, 32), (200, 30, 30)).save(path.with_suffix(".png"))
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Linked picture"
    slide.shapes.title.text_frame.paragraphs[0].runs[0].hyperlink.address = "https://example.com/roadmap"
    picture = slide.shapes.add_picture(str(path.with_suffix(".png")), Inches(1), Inches(2), Inches(3), Inches(3))
    link = slide.part.relate_to(url, RELATIONSHIP_TYPE.IMAGE, is_external=True)
    blip = picture._element.find(".//" + qn("a:blip"))
    del blip.attrib[qn("r:embed")]
    blip.set(qn("r:link"), link)
    deck.save(path)
    return path
