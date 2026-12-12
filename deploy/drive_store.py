"""
Saves and reads a user's files in their own Google Drive, using the drive.file permission: the app can only
touch files and folders it created itself. Used for the encrypted settings file.
"""
import json, urllib.request, uuid

FOLDER_NAME = "JobBot"


def _call(method, url, token, data=None, headers=None):
    h = {"Authorization": f"Bearer {token}"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def ensure_folder(token, folder_id):
    if folder_id:
        return folder_id
    body = json.dumps({"name": FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"}).encode()
    out = json.loads(_call("POST", "https://www.googleapis.com/drive/v3/files", token, body,
                           {"Content-Type": "application/json"}))
    return out["id"]


def save_file(token, folder_id, file_id, name, data):
    boundary = "jobbot" + uuid.uuid4().hex
    meta = {"name": name} if file_id else {"name": name, "parents": [folder_id]}
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
            f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{boundary}--".encode()
    headers = {"Content-Type": f"multipart/related; boundary={boundary}"}
    if file_id:
        url = f"https://www.googleapis.com/upload/drive/v3/files/{file_id}?uploadType=multipart"
        return json.loads(_call("PATCH", url, token, body, headers))["id"]
    url = "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart"
    return json.loads(_call("POST", url, token, body, headers))["id"]


def read_file(token, file_id):
    return _call("GET", f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media", token)


def delete_file(token, file_id):
    try:
        _call("DELETE", f"https://www.googleapis.com/drive/v3/files/{file_id}", token)
    except OSError:
        pass
