"""Local software verification ledger, separate from dataset/scientific validity."""
from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess

from .figure_catalog import scientific_plot_catalog, scientific_plot_workspace_ref

_DIRECTORY = Path(__file__).resolve().parent
_ROOT = _DIRECTORY.parents[2]
_SOURCES = (
    'plot_palettes.py',
    'scientific_plot_contract.py', 'scientific_plot_suite.py', 'scientific_plot_sources.py',
    'scientific_plot_artifacts.py', 'scientific_plot_images.py', 'scientific_plot_revisions.py',
    'plot_adapters_bulk.py', 'plot_adapters_expression.py', 'plot_adapters_advanced.py',
    'plot_adapters_spatial.py', 'plot_adapters_diagnostics.py', 'plot_adapters_scrna_population.py', 'figure_catalog.py',
    'scientific_plot_verification.py', 'bulk_plot_service.py', 'workbench_ui.py',
    'assets/scientific-palettes.js', 'assets/scientific-plot-panels.js',
    'assets/scientific-plot-workbench.js', 'assets/bulk-scientific-figure.js',
    'assets/workbench-ui.html', 'assets/workbench-artifacts.js',
    'assets/workbench-studio.js', 'sidecar_charts.py',
    'sidecar_chart_marks.py', 'sidecar_chart_plotly.py',
)
_RECEIPT_PLOT_OWNERS = (
    'mcp/kernel_figures.py', 'mcp/plot_sidecars.py', 'mcp/review_evidence.py',
    'platform/control_plane_studio.py', 'platform/workbench_plotly.py',
    'platform/workbench_receipt_plots.py', 'platform/workbench_ui.py',
    'platform/workbench_http.py', 'platform/workbench_ui_projection.py',
)
LEDGER = _DIRECTORY / 'assets/scientific-plot-verification.json'


def diagnostic_plot_state(*, rendered, render_verified, image_accessible,
                          scientific_assessment, matched_threats=()):
    """Project distinct supplied evidence states, never infer science from pixels.

    Callers must bind these observations to their actual artifact and recipient.
    A quantitative alternative names only the independently evaluated threats;
    it does not imply image access, visual assessment or reference validity.
    """
    if (any(type(value) is not bool for value in (rendered, render_verified, image_accessible))
            or (render_verified or image_accessible) and not rendered
            or scientific_assessment not in {'unavailable', 'pending', 'assessed', 'matched_quantitative_alternative'}
            or not isinstance(matched_threats, (list, tuple)) or len(matched_threats) > 128
            or any(type(item) is not str or not item.strip() or len(item) > 128 for item in matched_threats)
            or len(set(matched_threats)) != len(matched_threats)
            or scientific_assessment == 'matched_quantitative_alternative' and not matched_threats):
        raise ValueError('Plot evidence states require separate coherent rendering, access and assessment observations')
    return {'rendered': rendered, 'render_verified': render_verified, 'image_accessible': image_accessible,
        'scientific_assessment': scientific_assessment, 'matched_threats': list(matched_threats),
        'reference_or_topology_validity_established_by_rendering': False}


def implementation_identity():
    files = {name: hashlib.sha256((_DIRECTORY / name).read_bytes()).hexdigest() for name in _SOURCES}
    for owner in _RECEIPT_PLOT_OWNERS:
        files[owner] = hashlib.sha256((_DIRECTORY.parent / owner).read_bytes()).hexdigest()
    environment = {'python': platform.python_version(),
                   **{name: metadata.version(name) for name in ('numpy', 'scipy', 'matplotlib')}}
    value = {'format': 'devbench.plot-implementation/1', 'files': files, 'environment': environment}
    value['sha256'] = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return value


def verification_records(identity=None):
    identity = identity or implementation_identity()
    if not LEDGER.is_file():
        return [], 'verification_ledger_absent'
    raw = LEDGER.read_bytes()
    if len(raw) > 4_000_000:
        raise ValueError('Plot verification ledger exceeds its software metadata budget')
    value = json.loads(raw)
    if value.get('format') != 'devbench.plot-verification-ledger/1':
        raise ValueError('Unsupported plot verification ledger')
    if value.get('implementation_sha256') != identity['sha256']:
        return [], 'implementation_changed_since_verification'
    records = value.get('records')
    if not isinstance(records, list) or len(records) > 200:
        raise ValueError('Invalid plot verification records')
    return records, 'local_software_evidence_bound'


def verified_capability_catalog(workspace=None):
    identity = implementation_identity()
    evidence, status = verification_records(identity)
    reference = scientific_plot_workspace_ref(workspace) if workspace is not None else None
    return {'format': 'devbench.plot-capability-catalog/1',
            'implementation_sha256': identity['sha256'], 'verification_status': status,
            'workspace_ref': reference,
            'capabilities': scientific_plot_catalog(workspace, workspace_ref=reference,
                implementation_sha256=identity['sha256'], verification_evidence=evidence),
            'scope': 'Local software rendering verification; dataset validity and scientific qualification are separate.',
            'diagnostic_evidence_dimensions': ['rendered', 'render_verified', 'image_accessible', 'scientific_assessment'],
            'diagnostic_plot_state': diagnostic_plot_state(rendered=False, render_verified=False,
                image_accessible=False, scientific_assessment='unavailable'),
            'scientific_validity_established': False}


_NODE_PANEL_CHECK_SCRIPT = """
const f = require(process.argv[1]);
globalThis.createImageBitmap = async (blob) => {
  const bytes = await blob.arrayBuffer();
  const view = new DataView(bytes);
  return { width: view.getUint32(16), height: view.getUint32(20), close() {} };
};
function geometry(m, b = m.bounds) {
  const width = 500, height = 400, left = 40, right = 20, top = 30, bottom = 40, pw = 440, ph = 330;
  return {
    width, height, m: { left, right, top, bottom }, pw, ph, bounds: b, rows: [],
    sx: x => left + (x - b[0]) / (b[1] - b[0]) * pw,
    sy: y => top + (b[3] - y) / (b[3] - b[2]) * ph,
  };
}
function recordingContext() {
  const calls = [], ctx = { calls };
  for (const k of ['save', 'restore', 'beginPath', 'closePath', 'moveTo', 'lineTo', 'arc', 'ellipse',
    'rect', 'fill', 'stroke', 'clip', 'quadraticCurveTo', 'bezierCurveTo', 'fillText', 'strokeText',
    'setLineDash', 'transform', 'drawImage']) {
    ctx[k] = (...args) => calls.push([k, ...args]);
  }
  return ctx;
}
(async () => {
  const workspace = JSON.parse(require('fs').readFileSync(0, 'utf8'));
  await f.loadAssets(workspace);
  const results = [];
  for (const panel of workspace.panels) {
    const m = f.project(workspace, panel.id);
    const g = geometry(m);
    const ctx = recordingContext();
    const d = f.drawMarks(ctx, m, g, {});
    const svg = f.svgMarks(m, g, {}, 'complete');
    if (m.rows.length !== panel.rows.length) throw new Error(panel.id + ': row count mismatch');
    if (d.drawnMarks !== panel.marks.length || d.omittedMarks.length !== 0) {
      throw new Error(panel.id + ': mark draw mismatch');
    }
    if (panel.marks.length > 0 && !svg.includes('data-mark-index=')) {
      throw new Error(panel.id + ': svg mark output missing');
    }
    if ((svg.match(/data-source-keys=/g) || []).length !== panel.marks.length) {
      throw new Error(panel.id + ': svg mark count mismatch');
    }
    results.push({ id: panel.id, drawn: d.drawnMarks });
  }
  console.log(JSON.stringify({ ok: true, panels: results.length }));
})().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


def _default_browser_check(workspace):
    node = shutil.which('node')
    if not node:
        raise RuntimeError('node_runtime_unavailable_for_browser_rendering_check')
    panel_js = _DIRECTORY / 'assets/scientific-plot-panels.js'
    result = subprocess.run(
        [node, '-e', _NODE_PANEL_CHECK_SCRIPT, str(panel_js)],
        input=json.dumps(workspace, allow_nan=False),
        text=True,
        capture_output=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise ValueError(f'browser_rendering_check_failed: {result.stderr.strip()}')
    payload = json.loads(result.stdout)
    if not payload.get('ok'):
        raise ValueError('browser_rendering_check_did_not_pass')
    return payload


def _resolve_evidence_refs(capability, evidence_paths=None):
    if evidence_paths:
        paths = [Path(p) for p in evidence_paths]
    else:
        from . import (
            plot_adapters_advanced, plot_adapters_bulk, plot_adapters_diagnostics,
            plot_adapters_expression, plot_adapters_scrna_population, plot_adapters_spatial,
        )
        adapter_modules = [
            ('bulk', plot_adapters_bulk),
            ('expression', plot_adapters_expression),
            ('advanced', plot_adapters_advanced),
            ('spatial', plot_adapters_spatial),
            ('diagnostics', plot_adapters_diagnostics),
            ('scrna_population', plot_adapters_scrna_population),
        ]
        paths = []
        for family_name, module in adapter_modules:
            if capability in getattr(module, 'CAPABILITIES', {}):
                paths.append(Path(module.__file__).resolve())
                test_file = _ROOT / f'tests/test_plot_adapters_{family_name}.py'
                if test_file.is_file():
                    paths.append(test_file)
                break
        if not paths:
            paths.append(_DIRECTORY / 'scientific_plot_suite.py')
    refs = []
    for path in paths:
        if not path.is_file():
            raise ValueError(f'verification_evidence_file_missing: {path}')
        try:
            rel = path.resolve().relative_to(_ROOT.resolve()).as_posix()
        except ValueError:
            rel = path.name
        refs.append({
            'path': rel,
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    return refs


def verify_capability_packet(
    packet,
    *,
    identity=None,
    evidence_paths=None,
    browser_check_fn=None,
    source_kind='synthetic',
):
    """Run real source-binding, axis-unit, full-range, export, and browser checks on a packet."""
    from .scientific_plot_artifacts import export_coverage, render_scientific_plot
    from .scientific_plot_suite import prepare_scientific_plot_workspace

    identity = identity or implementation_identity()
    capability = packet['capability']
    workspace = prepare_scientific_plot_workspace(
        {'format': 'devbench.scientific-plot-input/1', 'plots': [packet]},
        source={'sha256': 'a' * 64, 'run_id': f'verification-{capability}', 'kind': source_kind},
    )
    checks = {}

    # 1. source_binding
    workspace_ref = scientific_plot_workspace_ref(workspace)
    catalog_rows = scientific_plot_catalog(workspace, workspace_ref=workspace_ref)
    cap_row = next(row for row in catalog_rows if row['id'] == capability)
    if not cap_row['data_availability']['available']:
        raise ValueError(f'source_binding_unavailable:{capability}')
    checks['source_binding'] = 'passed'

    # 2. axis_units & finite JSON
    json.dumps(workspace, allow_nan=False)
    for panel in workspace['panels']:
        for axis_key in ('x', 'y'):
            axis = panel['axes'][axis_key]
            if not all(isinstance(axis.get(k), str) and axis[k].strip() for k in ('label', 'unit', 'transform')):
                raise ValueError(f'axis_units_invalid:{capability}:{panel["id"]}:{axis_key}')
    checks['axis_units'] = 'passed'

    # 3 & 4. full_range + real SVG/PNG/PDF exports
    for panel in workspace['panels']:
        req = {'panel_id': panel['id'], 'scope': 'complete'}
        cov = export_coverage(workspace, req)
        if cov['coverage']['truncated'] is not False or cov['coverage']['submitted_marks'] != len(panel['marks']):
            raise ValueError(f'full_range_coverage_mismatch:{capability}:{panel["id"]}')
        svg_bytes = render_scientific_plot(workspace, req, format='svg')
        if b'<svg' not in svg_bytes:
            raise ValueError(f'svg_export_invalid:{capability}:{panel["id"]}')
        png_bytes = render_scientific_plot(workspace, req, format='png')
        if not png_bytes.startswith(b'\x89PNG'):
            raise ValueError(f'png_export_invalid:{capability}:{panel["id"]}')
        pdf_bytes = render_scientific_plot(workspace, req, format='pdf')
        if not pdf_bytes.startswith(b'%PDF-'):
            raise ValueError(f'pdf_export_invalid:{capability}:{panel["id"]}')
    checks['full_range'] = 'passed'
    checks['exports'] = 'passed'

    # 5. browser_rendering
    checker = browser_check_fn or _default_browser_check
    checker(workspace)
    checks['browser_rendering'] = 'passed'

    return {
        'capability': capability,
        'scope': 'software_rendering',
        'status': 'passed',
        'tested_workspace_sha256': workspace_ref['sha256'],
        'source_kind': source_kind,
        'implementation_sha256': identity['sha256'],
        'checks': checks,
        'evidence_refs': _resolve_evidence_refs(capability, evidence_paths),
    }


def _default_verification_packets():
    import importlib.util
    packets = []
    for name in ('bulk', 'expression', 'advanced', 'spatial', 'diagnostics', 'scrna_population'):
        test_path = _ROOT / f'tests/test_plot_adapters_{name}.py'
        spec = importlib.util.spec_from_file_location(f'devbench_verify_fixture_{name}', test_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        packets.extend(module.fixture_packets())
    return packets


def build_verification_ledger(
    packets=None,
    *,
    evidence_paths=None,
    browser_check_fn=None,
    write=False,
    source_kind='synthetic',
):
    """Build and optionally write assets/scientific-plot-verification.json using genuine checks."""
    identity = implementation_identity()
    packet_list = list(_default_verification_packets() if packets is None else packets)
    packet_list.sort(key=lambda item: item['capability'])
    records = [
        verify_capability_packet(
            packet,
            identity=identity,
            evidence_paths=evidence_paths,
            browser_check_fn=browser_check_fn,
            source_kind=source_kind,
        )
        for packet in packet_list
    ]
    ledger = {
        'format': 'devbench.plot-verification-ledger/1',
        'implementation_sha256': identity['sha256'],
        'environment': identity['environment'],
        'records': records,
    }
    if write:
        if implementation_identity()['sha256'] != identity['sha256']:
            raise ValueError('Plot implementation changed during verification')
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        tmp = LEDGER.with_suffix(f'.tmp.{os.getpid()}.json')
        tmp.write_text(json.dumps(ledger, sort_keys=True, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        os.replace(tmp, LEDGER)
    return ledger


def main(argv=None):
    parser = argparse.ArgumentParser(description='Generate or verify scientific plot verification ledger.')
    parser.add_argument('--generate', action='store_true', help='Run checks across all fixture packets and write LEDGER.')
    args = parser.parse_args(argv)
    if args.generate:
        ledger = build_verification_ledger(write=True)
        catalog = verified_capability_catalog()
        print(json.dumps({
            'verification_status': catalog['verification_status'],
            'implementation_sha256': catalog['implementation_sha256'],
            'record_count': len(ledger['records']),
            'ledger_path': str(LEDGER),
        }, indent=2))
        verified = catalog['verification_status'] == 'local_software_evidence_bound'
        return 0 if verified else 1
    catalog = verified_capability_catalog()
    print(json.dumps({
        'verification_status': catalog['verification_status'],
        'implementation_sha256': catalog['implementation_sha256'],
    }, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
