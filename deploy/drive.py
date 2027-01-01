"""
Fetches a user's chosen documents from their Google Drive into their working folder, before each job.
Files stay in their Drive. Only the files they picked are read (drive.file access). Nothing is written back.
The CV is also turned into text for scoring and letters.
"""
import io, json, os, urllib.request
import auth
import usersecrets

NAMES = {"cv": "cv", "national_id": "national_id", "secondary_cert": "secondary_cert", "school_leaving": "school_leaving", "service_cert": "service_cert",
         "degree_result": "degree_result", "transcript": "transcript", "other": "other"}


def fetch_documents(user_id, folder):
    """Downloads the user's documents into folder/documents/ and writes the index the bot reads.
    Returns the number downloaded, or 0 if the user has connected no Drive."""
    rows = auth.get_documents(user_id)
    if not rows:
        return 0
    refresh = usersecrets._refresh_token(user_id)
    if not refresh:
        raise RuntimeError("Google Drive is not connected. Connect it in Settings.")
    token = auth.drive_access_token(refresh)
    index, count = {}, 0
    os.makedirs(os.path.join(folder, "documents"), exist_ok=True)
    for kind, file_id, label in rows:
        req = urllib.request.Request(f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media",
                                     headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
        name = f"documents/{NAMES.get(kind, kind)}.pdf"  # uploads are always PDF
        open(os.path.join(folder, name), "wb").write(data)
        index[kind] = name
        count += 1
        if kind == "cv":
            _cv_text(folder, data)
    json.dump(index, open(os.path.join(folder, "documents", "index.json"), "w"), indent=1)
    return count


def _cv_text(folder, pdf_bytes):
    os.makedirs(os.path.join(folder, "cv"), exist_ok=True)
    open(os.path.join(folder, "cv", "cv.pdf"), "wb").write(pdf_bytes)
    try:
        from pypdf import PdfReader
        text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf_bytes)).pages)
        open(os.path.join(folder, "cv", "cv.txt"), "w", encoding="utf-8").write(text)
    except Exception:
        pass
