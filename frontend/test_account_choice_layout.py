"""Computed-style and responsive checks against the application's actual CSS."""
import json
from pathlib import Path
import tempfile
import unittest

from frontend.browser_test_support import run_edge_probe

ROOT = Path(__file__).resolve().parent.parent
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


class AccountChoiceLayoutTests(unittest.TestCase):
    @unittest.skipUnless(EDGE.exists(), "Microsoft Edge not installed")
    def test_native_button_descendants_have_contrast_and_wrap_inside_dock(self):
        css = (ROOT / "frontend/assets/styles.css").read_text(encoding="utf-8")
        buttons = "".join(f'<button><p><span>{label} Account</span></p></button>' for label in ("Savings", "Salary", "Current"))
        page = """<!doctype html><meta charset="utf-8"><style>html,body{margin:0} *{box-sizing:border-box}
CSS
</style><div class="st-key-assistant-responsive-open"><div class="st-key-floating-assistant-dock">
<div data-testid="stVerticalBlockBorderWrapper"><div><div data-testid="stVerticalBlock">
<div data-testid="stLayoutWrapper"><div class="st-key-floating-assistant-header">Vaani AI</div></div>
<div data-testid="stLayoutWrapper"><div class="st-key-copilot-chat-scroll-area">
<div data-testid="stVerticalBlockBorderWrapper"><div data-testid="stVerticalBlock">
<p>Which account would you like?</p><div class="st-key-account-type-choices" style="width:260px;max-width:100%">
<div data-testid="stHorizontalBlock" style="display:flex">BUTTONS</div></div>
</div></div></div></div>
<div data-testid="stLayoutWrapper"><div class="st-key-copilot-sticky-composer"><textarea aria-label="Ask Vaani"></textarea></div></div>
</div></div></div></div></div><div id="metrics"></div><script>
const host=document.querySelector('.st-key-copilot-chat-scroll-area');
const inner=host.querySelector('[data-testid="stVerticalBlock"]');
const results=[...document.querySelectorAll('.st-key-account-type-choices button')].map(button=>{
const r=button.getBoundingClientRect(), t=getComputedStyle(button.querySelector('span')), b=getComputedStyle(button);
return {text:button.textContent,color:t.color,background:b.backgroundColor,width:r.width,height:r.height,top:r.top,right:r.right};});
const dock=document.querySelector('.st-key-floating-assistant-dock').getBoundingClientRect();
document.getElementById('metrics').textContent=JSON.stringify({results,dockRight:dock.right,outerOverflow:getComputedStyle(host).overflowY,innerOverflow:getComputedStyle(inner).overflowY});
</script>""".replace("CSS", css).replace("BUTTONS", buttons)
        measurements = []
        with tempfile.TemporaryDirectory() as td:
            file = Path(td) / "choices.html"
            file.write_text(page, encoding="utf-8")
            for width, height in ((1440, 900), (390, 844)):
                proc = run_edge_probe(EDGE, td, width, height, file)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                raw = proc.stdout.split('<div id="metrics">', 1)[1].split("</div>", 1)[0]
                metrics = json.loads(raw)
                measurements.append(metrics)
                self.assertEqual([row["text"] for row in metrics["results"]], ["Savings Account", "Salary Account", "Current Account"])
                for row in metrics["results"]:
                    self.assertEqual(row["color"], "rgb(53, 32, 94)")
                    self.assertEqual(row["background"], "rgb(255, 255, 255)")
                    self.assertGreaterEqual(row["height"], 44)
                    self.assertLessEqual(row["right"], metrics["dockRight"])
                self.assertGreater(metrics["results"][-1]["top"], metrics["results"][0]["top"])
                self.assertEqual(metrics["outerOverflow"], "auto")
                self.assertEqual(metrics["innerOverflow"], "visible")
        (ROOT / "reports/account_ux_choice_layout.json").write_text(json.dumps(measurements, indent=2), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
