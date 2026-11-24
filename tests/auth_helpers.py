import re
from email import policy
from email.parser import BytesParser
from pathlib import Path


def email_code(directory, email):
    paths = sorted(Path(directory).glob("*.eml"), key=lambda path: path.stat().st_mtime_ns, reverse=True)
    for path in paths:
        message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        if message["To"] == email:
            return re.search(r"\b[0-9]{6}\b", message.get_content())[0]
    raise AssertionError("No confirmation email found")
