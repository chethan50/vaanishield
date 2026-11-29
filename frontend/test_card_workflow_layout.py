"""Check actual dock CSS for readable native workflow button descendants."""
import json
from pathlib import Path
import tempfile
import unittest

from frontend.browser_test_support import run_edge_probe

ROOT = Path(__file__).resolve().parents[1]
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


class CardWorkflowLayoutTests(unittest.TestCase):
    @unittest.skipUnless(EDGE.exists(), "Microsoft Edge not installed")
    def test_workflow_decisions_and_private_review_buttons_have_contrast(self):
        css = (ROOT / "frontend/assets/styles.css").read_text(encoding="utf-8")
        controls = ''.join(f'<div class="{key}"><button kind="{kind}"><p><span>{label}</span></p></button></div>'
            for key, kind, label in (
                ("st-key-card-workflow-review-chat-CRR", "secondary", "Save delivery address"),
                ("st-key-card-workflow-decision-chat-token", "secondary", "Cancel this confirmation"),
                ("st-key-chat-replacement-offer-token", "secondary", "Request a replacement"),
                ("st-key-card-workflow-confirmation-token", "primary", "Confirm permanent block")))
        page = '<!doctype html><meta charset="utf-8"><style>' + css + '</style><div class="st-key-floating-assistant-dock">' + controls + '''</div><div id="metrics"></div><script>
document.getElementById('metrics').textContent=JSON.stringify([...document.querySelectorAll('button')].map(b=>({color:getComputedStyle(b.querySelector('span')).color,background:getComputedStyle(b).backgroundColor})));
</script>'''
        measurements=[]
        with tempfile.TemporaryDirectory() as td:
            file=Path(td)/"workflow.html"
            file.write_text(page,encoding="utf-8")
            for width,height in ((1440,900),(390,844)):
                proc=run_edge_probe(EDGE,td,width,height,file)
                self.assertEqual(proc.returncode,0,proc.stderr)
                metrics=json.loads(proc.stdout.split('<div id="metrics">',1)[1].split('</div>',1)[0])
                self.assertEqual(len(metrics),4)
                self.assertEqual(metrics[:3],[{"color":"rgb(53, 32, 94)","background":"rgb(255, 255, 255)"}]*3)
                self.assertEqual(metrics[3],{"color":"rgb(255, 255, 255)","background":"rgb(85, 48, 146)"})
                measurements.append({"width":width,"buttons":metrics})
        (ROOT/"reports/card_replacement_button_contrast.json").write_text(json.dumps(measurements,indent=2),encoding="utf-8")

    @staticmethod
    def _contrast_ratio(fg_rgb: str, bg_rgb: str) -> float:
        def _parse(rgb_str: str) -> tuple[float, float, float]:
            nums = [int(x.strip()) for x in rgb_str.split("(", 1)[1].split(")", 1)[0].split(",")[:3]]
            def _lin(c: int) -> float:
                s = c / 255.0
                return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
            return _lin(nums[0]), _lin(nums[1]), _lin(nums[2])
        def _lum(rgb: tuple[float, float, float]) -> float:
            return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        l1 = _lum(_parse(fg_rgb))
        l2 = _lum(_parse(bg_rgb))
        hi, lo = max(l1, l2), min(l1, l2)
        return (hi + 0.05) / (lo + 0.05)

    @unittest.skipUnless(EDGE.exists(), "Microsoft Edge not installed")
    def test_replacement_buttons_enabled_and_disabled_readable_inside_chat_message_and_panel(self):
        """Regression test: dock/panel stChatMessage white-text rules must not bleach replacement buttons."""
        css = (ROOT / "frontend/assets/styles.css").read_text(encoding="utf-8")
        buttons_html = (
            '<div data-testid="stChatMessage">'
            '  <div class="st-key-chat-replacement-offer-abc">'
            '    <button kind="secondary" data-testid="stBaseButton-secondary"><p><span>Request a replacement</span></p></button>'
            '  </div>'
            '  <div class="st-key-card-workflow-review-chat-CRR123">'
            '    <div data-testid="stFormSubmitButton">'
            '      <button kind="secondaryFormSubmit" data-testid="stBaseButton-secondaryFormSubmit"><p><span>Save delivery address</span></p></button>'
            '    </div>'
            '    <button kind="secondary" data-testid="stBaseButton-secondary" disabled><p><span>Review replacement for confirmation</span></p></button>'
            '    <button kind="secondary" data-testid="stBaseButton-secondary"><p><span>Request cancellation</span></p></button>'
            '  </div>'
            '  <div class="st-key-card-workflow-decision-chat-tok">'
            '    <button kind="primary" data-testid="stBaseButton-primary" disabled><p><span>Confirm workflow action</span></p></button>'
            '    <button kind="primary" data-testid="stBaseButton-primary"><p><span>Confirm workflow action</span></p></button>'
            '  </div>'
            '</div>'
        )
        page = (
            '<!doctype html><meta charset="utf-8"><style>' + css + '</style>'
            '<div class="st-key-floating-assistant-dock">' + buttons_html + '</div>'
            '<div class="st-key-floating-assistant-panel">' + buttons_html + '</div>'
            '<div id="metrics"></div>'
            '<script>'
            'document.getElementById("metrics").textContent = JSON.stringify('
            '[...document.querySelectorAll("button")].map(b => ({'
            'label: b.textContent.trim(), disabled: b.disabled,'
            'color: getComputedStyle(b.querySelector("span")).color,'
            'background: getComputedStyle(b).backgroundColor,'
            'opacity: getComputedStyle(b).opacity,'
            'minHeight: getComputedStyle(b).minHeight'
            '})));'
            '</script>'
        )
        with tempfile.TemporaryDirectory() as td:
            file = Path(td) / "workflow_states.html"
            file.write_text(page, encoding="utf-8")
            for width, height in ((1440, 900), (390, 844)):
                proc = run_edge_probe(EDGE, td, width, height, file)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                metrics = json.loads(proc.stdout.split('<div id="metrics">', 1)[1].split('</div>', 1)[0])
                self.assertEqual(len(metrics), 12)  # 6 controls x 2 containers (dock + panel)
                for item in metrics:
                    ratio = self._contrast_ratio(item["color"], item["background"])
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"Insufficient contrast ({ratio:.2f}:1) at {width}px for {item}",
                    )
                    self.assertEqual(item["opacity"], "1")
                    if item["disabled"]:
                        self.assertEqual(item["background"], "rgb(237, 233, 254)")
                        self.assertEqual(item["color"], "rgb(74, 59, 105)")
