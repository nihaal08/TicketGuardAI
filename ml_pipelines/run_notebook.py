"""Execute every code cell of a notebook top-to-bottom in one namespace.

Usage (from ml_pipelines/):  ../venv/Scripts/python.exe run_notebook.py <file.ipynb>
Prints 'ALL CELLS OK' on success; exits non-zero on the first failing cell.
"""
import json
import os
import sys
import traceback
from pathlib import Path

os.environ.setdefault('MPLBACKEND', 'Agg')   # headless: never block on plt.show()
import matplotlib
matplotlib.use('Agg')

nb_path = Path(sys.argv[1])
nb = json.loads(nb_path.read_text(encoding='utf-8'))

g = {'__name__': '__main__'}
for i, cell in enumerate(nb['cells']):
    if cell['cell_type'] != 'code':
        continue
    src = ''.join(cell['source'])
    print(f'--- cell {i} ---', flush=True)
    try:
        exec(compile(src, f'{nb_path.name}:cell{i}', 'exec'), g)
    except Exception:
        print(f'FAILED at cell {i}', flush=True)
        traceback.print_exc()
        sys.exit(1)

print('ALL CELLS OK')
