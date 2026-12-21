"""What an uploaded document may be, checked on the server from the file itself.

The browser's file picker and the file name are only hints: a web page or script renamed to report.pdf has
the right extension but the wrong content. Every document is checked here for
- an allowed extension,
- content that really is that kind of file (its first bytes, and for .docx the parts a Word file has),
- a size limit per kind of file (MAX_CONTENT_LENGTH in core/config.py caps the whole request at 16 MB).

Stored files are then served only after a permission check, as downloads, with a sandboxing CSP
(see app.uploaded_file), so even a file that slipped through could not run in the app's pages.
"""
import zipfile

MB = 1024 * 1024
_PNG, _JPEG, _OLE, _ZIP = b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff', b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1', b'PK\x03\x04'

# extension -> (accepted first bytes, largest size in MB, mimetype it is served with)
DOCUMENT_KINDS = {
    'pdf': ((b'%PDF-',), 10, 'application/pdf'),
    'png': ((_PNG,), 10, 'image/png'),
    'jpg': ((_JPEG,), 10, 'image/jpeg'),
    'jpeg': ((_JPEG,), 10, 'image/jpeg'),
    'doc': ((_OLE,), 10, 'application/msword'),
    'docx': ((_ZIP,), 10, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
}
DOCUMENT_EXTENSIONS = set(DOCUMENT_KINDS)
INLINE_KINDS = {'pdf', 'png', 'jpg', 'jpeg'}         # shown in the browser; Word files always download


def extension(filename):
    return filename.rsplit('.', 1)[-1].lower() if filename and '.' in filename else ''


def _size(stream):
    pos = stream.tell()
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(pos)
    return size


def document_problem(upload):
    """Why this upload can't be stored as a document, or None. Leaves the stream at the start."""
    ext = extension(getattr(upload, 'filename', ''))
    if ext not in DOCUMENT_KINDS:
        return 'Upload a PDF, PNG or JPG image, or a Word file (.doc or .docx).'
    signatures, max_mb, _ = DOCUMENT_KINDS[ext]
    stream = upload.stream
    try:
        stream.seek(0)
        if _size(stream) > max_mb * MB:
            return f'That file is larger than {max_mb} MB.'
        head = stream.read(16)
        if not any(head.startswith(sig) for sig in signatures):
            return f'That file is not really a .{ext} file. Upload the original document.'
        if ext == 'docx':
            stream.seek(0)
            try:
                with zipfile.ZipFile(stream) as z:
                    names = set(z.namelist())
            except zipfile.BadZipFile:
                names = set()
            if '[Content_Types].xml' not in names or 'word/document.xml' not in names:
                return 'That file is not a Word document. Upload the original .docx file.'
        return None
    finally:
        stream.seek(0)


def served_type(filename):
    """(mimetype, inline?) for sending a stored document back."""
    ext = extension(filename)
    kind = DOCUMENT_KINDS.get(ext)
    return (kind[2] if kind else 'application/octet-stream'), ext in INLINE_KINDS
