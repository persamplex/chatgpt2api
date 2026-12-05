"""Run from release root with python -m unittest discover -s tests."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from chatgpt_web2api.turn_dom import probe

class ProbeTest(unittest.TestCase):
    def test_virtualized_turn(self):
        chrome = os.getenv("CHROME_PATH")
        if not chrome:
            self.skipTest("Set CHROME_PATH")
        expr = probe({"path": "", "keys": ["old"]}, "سؤال", None)
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp, "sample.html")
            page.write_text("""<meta charset=utf-8><main><div data-turn-key=old>old answer</div>
            <div data-turn-key=new><div data-talvt-turn-state=complete>
            <div class=whitespace-pre-wrap>سؤال</div><div class=markdown>پاسخ<pre>print(15)<button>Copy</button></pre></div>
            <div class=turn-action-controls><button>Copy</button></div></div></div></main>
            <script>const got=JSON.parse(""" + expr.replace('"path": ""','"path": location.pathname') + """);
            document.title=got.key==='new' && got.state==='complete' && got.text.includes('پاسخ') &&
            got.text.includes('print(15)') && !got.text.includes('Copy') && !got.text.includes('سؤال')?'PASS':'FAIL';</script>""", encoding="utf-8")
            out = subprocess.check_output([chrome, "--headless", "--disable-gpu",
                "--user-data-dir="+tmp+"/profile", "--dump-dom", page.as_uri()],timeout=30)
            self.assertIn(b"<title>PASS</title>", out)

    def test_selects_visible_editor_when_hidden_editor_matches_first(self):
        chrome = os.getenv("CHROME_PATH")
        if not chrome:
            self.skipTest("Set CHROME_PATH")
        from chatgpt_web2api.selectors import visible_editor

        locator = visible_editor(json.dumps('[role="textbox"]'))
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp, "editors.html")
            page.write_text(
                '<div hidden><div role="textbox" id="hidden">First</div></div>'
                '<div role="textbox" id="visible">Second</div>'
                f"<script>document.title = {locator}?.id;</script>",
                encoding="utf-8",
            )
            out = subprocess.check_output(
                [chrome, "--headless", "--disable-gpu",
                 "--user-data-dir=" + tmp + "/profile", "--dump-dom", page.as_uri()],
                timeout=30,
            )
        self.assertIn(b"<title>visible</title>", out)
