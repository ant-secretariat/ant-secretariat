"""수집 모듈을 import만 해서는 pykrx(=KRX 로그인)를 불러오지 않는다."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_importing_loaders_does_not_import_pykrx():
    code = (
        "import sys; import crawling.market_loader, crawling.sim_loader, crawling.collectors.investor_flow; "
        "print('pykrx' in sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={**__import__("os").environ, "PYTHONPATH": str(ROOT), "KRX_ID": "", "KRX_PW": ""})
    assert out.returncode == 0, out.stderr[-800:]
    assert out.stdout.strip().splitlines()[-1] == "False"
