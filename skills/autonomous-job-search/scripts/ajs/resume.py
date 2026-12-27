from pathlib import Path
import zipfile,xml.etree.ElementTree as ET

def extract(path):
    p=Path(path)
    if p.stat().st_size>20_000_000: raise ValueError("CV exceeds 20MB")
    if p.suffix.lower()==".txt": return p.read_text(encoding="utf-8")
    if p.suffix.lower()==".docx":
        with zipfile.ZipFile(p) as z:
            info=z.getinfo("word/document.xml")
            if info.file_size>20_000_000: raise ValueError("DOCX XML too large")
            root=ET.fromstring(z.read(info))
        ns={"w":"http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        return "\n".join("".join(t.text or "" for t in para.findall(".//w:t",ns)) for para in root.findall(".//w:p",ns))
    if p.suffix.lower()==".pdf":
        try: from pypdf import PdfReader
        except ImportError: raise ValueError("Install pypdf for PDF text extraction")
        return "\n".join(page.extract_text() or "" for page in PdfReader(p).pages)
    raise ValueError("Supported formats: TXT, DOCX, PDF")
