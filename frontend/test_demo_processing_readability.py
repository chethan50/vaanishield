"""Render production copilot CSS in Edge without contacting app/provider services."""
import html
import json
import os
from pathlib import Path
import re
import tempfile
import unittest

from frontend.browser_test_support import run_edge_probe

EDGE=Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')


@unittest.skipUnless(EDGE.exists() and os.environ.get('VAANISHIELD_RUN_BROWSER_TESTS') == '1',
                     'Optional Edge render check; set VAANISHIELD_RUN_BROWSER_TESTS=1 where browser processes are permitted')
class ProcessingReadabilityTests(unittest.TestCase):
    def test_processing_speaking_error_retry_and_idle_preserve_conversation_opacity(self):
        css=Path(__file__).with_name('assets').joinpath('styles.css').read_text(encoding='utf-8')
        css=re.sub(r'@import[^;]+;','',css)
        page='''<!doctype html><html><head><meta charset="utf-8"><style>
.stElementContainer[data-stale="true"] {opacity:.33;transition:opacity 1s;}
</style><style>'''+css+'''</style></head><body>
<div class="stElementContainer" id="outer" data-stale="true">
 <div class="st-key-floating-assistant-dock">
  <div class="stElementContainer" id="message" data-stale="true">Conversation remains readable.</div>
  <div data-testid="stSpinner" id="spinner">Preparing response...</div>
 </div>
</div><div class="stElementContainer" id="unrelated" data-stale="true">Other application content.</div>
<pre id="results"></pre><script>
const message=document.getElementById('message'), outer=document.getElementById('outer');
function opacity(element) {let total=1;for(let node=element;node;node=node.parentElement)total*=Number(getComputedStyle(node).opacity);return total;}
const results={};
for(const state of ['processing','speaking','error','retry','idle']) {
 outer.dataset.stale=String(['processing','retry'].includes(state));
 message.dataset.stale=outer.dataset.stale;
 results[state]={opacity:opacity(message),filter:getComputedStyle(message).filter,
                 spinnerVisible:getComputedStyle(document.getElementById('spinner')).display!=='none'};
}
results.unrelated=Number(getComputedStyle(document.getElementById('unrelated')).opacity);
document.getElementById('results').textContent=JSON.stringify(results);
</script></body></html>'''
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'processing.html'; path.write_text(page,encoding='utf-8')
            output=run_edge_probe(EDGE,directory,1280,900,path)
            match=re.search(r'<pre id="results">(.*?)</pre>',output.stdout,re.S)
            self.assertIsNotNone(match,'Headless browser did not return computed styles: '+str(output.returncode)+' '+output.stderr[:1400]+' '+output.stdout[:100])
            results=json.loads(html.unescape(match.group(1)))
        for state in ['processing','speaking','error','retry','idle']:
            self.assertEqual(results[state]['opacity'],1,state)
            self.assertEqual(results[state]['filter'],'none',state)
            self.assertTrue(results[state]['spinnerVisible'],state)
        self.assertEqual(results['unrelated'],.33)


if __name__=='__main__':
    unittest.main()
