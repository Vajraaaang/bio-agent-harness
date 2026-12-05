/* Shared, local-only presentation controls for the research studio. */
(function (root) {
  'use strict';

  function sessionLink(search) {
    const query = new URLSearchParams(search || '');
    const id = query.get('session_id');
    const view = query.get('view') || 'overview';
    return /^[a-f0-9]{32}$/.test(id || '') &&
      ['overview', 'findings', 'workflows', 'qc', 'figures', 'code', 'evidence'].includes(view)
      ? {id, view} : null;
  }

  const digest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
  const label = value => String(value).replaceAll('_', ' ');
  const node = (tag, text) => {
    const element = root.document.createElement(tag);
    if (text != null) element.textContent = text;
    return element;
  };
  const previewTypes = new Set(['code', 'csv', 'tsv', 'json', 'text', 'notebook', 'image']);
  const rawKinds = /(?:^|[_ .-])(counts?|matrix|expression|fastq|h5ad|bam|cram)(?:$|[_ .-])/i;

  function previewDescriptor(record, artifacts) {
    const candidate = record.artifact;
    if (!artifacts || !candidate || record.embargoed === true ||
        candidate.download_status === 'restricted_audit_entitlement_required' ||
        [record.representation, candidate.representation, candidate.artifact_type,
          candidate.name].some(value => typeof value === 'string' && rawKinds.test(value))) return null;
    try {
      const descriptor = artifacts.validateDescriptor(candidate);
      const expected = record.artifact_sha256;
      const kind = artifacts.previewKind(descriptor, 'evidence');
      if (!digest(expected) || descriptor.sha256 !== expected || !previewTypes.has(kind)) return null;
      const limit = kind === 'image' ? artifacts.limits.image_bytes : artifacts.limits.text_bytes;
      return descriptor.size_bytes <= limit ? {descriptor, kind, limit} : null;
    } catch (_) {
      return null;
    }
  }

  function renderPreview(host, data, descriptor, kind, artifacts) {
    if (kind === 'image') {
      const type = String(descriptor.content_type).split(';')[0];
      if (artifacts.rasterKind(data) !== type) throw new Error('The verified bytes are not the declared raster type.');
      const url = root.URL.createObjectURL(new Blob([data], {type}));
      const image = node('img');
      image.src = url;
      image.alt = descriptor.name;
      host.append(image);
      return url;
    }
    const text = new TextDecoder('utf-8', {fatal: true}).decode(data);
    if (kind === 'csv' || kind === 'tsv') {
      const parsed = artifacts.parseTable(text, kind);
      const table = node('table');
      const head = node('thead');
      const columns = node('tr');
      for (const name of parsed.columns) {
        const heading = node('th', name);
        heading.scope = 'col';
        columns.append(heading);
      }
      head.append(columns);
      const body = node('tbody');
      for (const row of parsed.rows) {
        const cells = node('tr');
        for (const item of row) cells.append(node('td', item == null ? '—' : String(item)));
        body.append(cells);
      }
      table.append(head, body);
      host.append(table);
      if (parsed.truncated) host.append(node('p', 'Showing the first ' + parsed.rows.length + ' rows.'));
    } else {
      const preview = kind === 'notebook' ? artifacts.notebookCode(text).source
        : kind === 'json' ? JSON.stringify(artifacts.parseJSON(text), null, 2) : text;
      host.append(node('pre', preview.slice(0, artifacts.limits.code_characters)));
    }
    return null;
  }

  let drawerController = null;
  let contextController = null;

  function mountDrawer(dialog, request) {
    const home = dialog.parentNode;
    const content = dialog.querySelector('[data-studio-receipt-content]');
    const dismiss = dialog.querySelector('[data-studio-receipt-close]');
    let generation = 0;
    let objectURL = null;
    let abort = null;
    let opener = null;

    function stopPreview() {
      generation++;
      abort?.abort();
      abort = null;
    }

    function reset() {
      stopPreview();
      if (objectURL) root.URL.revokeObjectURL(objectURL);
      objectURL = null;
      content.replaceChildren();
    }

    function finishClose() {
      reset();
      if (typeof dialog.hidePopover === 'function' && dialog.matches(':popover-open')) dialog.hidePopover();
      else if (dialog.open) dialog.close();
      dialog.hidden = true;
      dialog.returnValue = '';
      dialog.removeAttribute?.('data-closing');
      dialog.inert = false;
      if (home && dialog.parentNode !== home) home.append(dialog);
    }

    function close(restore = true) {
      if (dialog.hidden) return;
      if (!restore) {
        opener = null;
        finishClose();
        return;
      }
      if (dialog.hasAttribute?.('data-closing')) return;
      stopPreview();
      const stamp = generation;
      const trigger = opener;
      opener = null;
      dialog.setAttribute('data-closing', '');
      dialog.inert = true;
      if (trigger?.isConnected) trigger.focus({preventScroll: true});
      const motion = dialog.getAnimations?.() || [];
      if (!motion.length) {
        finishClose();
        return;
      }
      Promise.allSettled(motion.map(animation => animation.finished)).then(() => {
        if (stamp === generation) finishClose();
      });
    }

    function inspect(record) {
      if (!record || typeof record !== 'object') return;
      const exact = [
        ['Receipt SHA-256', record.receipt_sha256 || record.sha256],
        ['Artifact SHA-256', record.artifact_sha256],
        ['Plan SHA-256', record.plan_sha256],
        ['Package SHA-256', record.package_sha256],
      ].filter(([, value]) => digest(value));
      if (!exact.length) return;
      reset();
      if (dialog.hidden || dialog.hasAttribute?.('data-closing')) {
        opener = root.document.activeElement;
        // A modal makes siblings inert, including popovers outside its subtree.
        const owner = opener?.closest?.('dialog:modal') || home;
        if (owner && dialog.parentNode !== owner) owner.append(dialog);
      }
      dialog.removeAttribute?.('data-closing');
      dialog.inert = false;
      dialog.hidden = false;
      if (typeof dialog.showPopover === 'function') {
        if (!dialog.matches(':popover-open')) dialog.showPopover();
      } else if (!dialog.open) dialog.show();
      const facts = node('dl');
      for (const [name, value] of exact) {
        const details = node('dd');
        const code = node('code', value);
        const copy = node('button', 'Copy SHA-256');
        copy.type = 'button';
        copy.setAttribute('aria-label', 'Copy ' + name);
        copy.onclick = async () => {
          try {
            await root.navigator.clipboard.writeText(value);
            copy.textContent = 'Copied';
          } catch (_) {
            code.tabIndex = 0;
            code.focus();
            copy.textContent = 'Select the SHA-256 to copy';
          }
        };
        details.append(code, copy);
        facts.append(node('dt', name), details);
      }
      const deliveryText = record.embargoed === true ? 'Withheld'
        : record.delivery_status === 'verified' ? 'Verified' : record.delivery_status;
      const producerText = scientificTermLabel(record.step_id);
      const representationText = scientificTermLabel(record.representation);
      let epistemicText = null;
      if (record.evidence_level) {
        const tierText = evidenceTierLabel(record.evidence_level);
        const statusKey = typeof record.epistemic_status === 'string'
          ? record.epistemic_status.trim().toLowerCase() : '';
        if (statusKey && statusKey !== 'exploratory' && statusKey !== 'exploratory_only') {
          epistemicText = `${sentenceCase(statusKey)} · ${tierText}`;
        } else {
          epistemicText = tierText;
        }
      } else if (record.epistemic_status) {
        epistemicText = sentenceCase(record.epistemic_status);
      }
      const fields = [
        ['Producer', producerText],
        ['Generation', Number.isSafeInteger(record.generation) ? record.generation : null],
        ['Representation', representationText],
        ['Evidence level', epistemicText],
        ['Evidence scope', record.claim_scope],
        ['Delivery', deliveryText],
        ['Clinical release', record.clinical_release_allowed !== true ? 'Disabled (research use only)' : 'Enabled'],
      ];
      for (const [name, value] of fields) {
        if (typeof value === 'string' ? value.trim() !== '' : Number.isSafeInteger(value)) {
          facts.append(node('dt', name), node('dd', typeof value === 'number' ? String(value) : label(value)));
        }
      }
      content.append(facts);
      const artifacts = root.WorkbenchArtifactCanvas;
      const preview = previewDescriptor(record, artifacts);
      if (preview && typeof request === 'function') {
        const control = node('button', 'Preview verified artifact');
        control.type = 'button';
        const status = node('p');
        status.setAttribute('role', 'status');
        const host = node('div');
        host.className = 'studio-receipt-preview';
        control.onclick = async () => {
          const stamp = generation;
          control.disabled = true;
          status.textContent = 'Verifying artifact bytes…';
          abort = new AbortController();
          try {
            const response = await request(preview.descriptor.download_path, {signal: abort.signal});
            if (!response?.ok) throw new Error('Verified artifact is unavailable.');
            const data = await artifacts.readBounded(response, preview.limit, () => stamp !== generation);
            await artifacts.verifyBytes(data, preview.descriptor);
            if (stamp !== generation) return;
            objectURL = renderPreview(host, data, preview.descriptor, preview.kind, artifacts);
            status.textContent = 'SHA-256 verified.';
          } catch (error) {
            if (stamp === generation) {
              status.textContent = error.message || 'Verified artifact is unavailable.';
              control.disabled = false;
            }
          }
        };
        content.append(control, status, host);
      }
      dismiss.focus();
    }

    dialog.setAttribute?.('role', 'dialog');
    dismiss.addEventListener('click', () => close());
    dialog.addEventListener('click', event => {
      if (event.target === dialog) close();
    });
    dialog.addEventListener('cancel', event => {
      event.preventDefault();
      close();
    });
    dialog.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        close();
      }
    });
    root.document?.addEventListener?.('keydown', event => {
      if (event.key === 'Escape' && !dialog.hidden) {
        event.preventDefault();
        close();
      }
    }, true);
    root.document?.addEventListener?.('click', event => {
      if (dialog.hidden || dialog.hasAttribute?.('data-closing')) return;
      const target = event.target;
      if (target && typeof dialog.contains === 'function' && dialog.contains(target)) return;
      if (target?.closest?.('[data-studio-receipt-trigger]')) return;
      close();
    });
    drawerController = {inspect, close};
    return drawerController;
  }

  function mountTabIndicator(tabs) {
    if (!root.ResizeObserver || !root.MutationObserver) return;
    if (root.CSS?.supports?.('position-anchor: --studio-active-tab') &&
        root.CSS?.supports?.('inset-inline-start: anchor(self-start)')) return;
    const controls = tabs.querySelectorAll('[role=tab]');
    function position() {
      const active = tabs.querySelector('[aria-selected=true]:not([hidden])');
      if (tabs.hidden || !active?.offsetWidth) {
        delete tabs.dataset.indicator;
        return;
      }
      tabs.style.setProperty('--studio-tab-x', (active.offsetLeft + 8) + 'px');
      tabs.style.setProperty('--studio-tab-y', (active.offsetTop + active.offsetHeight - 2) + 'px');
      tabs.style.setProperty('--studio-tab-width', (active.offsetWidth - 16) + 'px');
      tabs.dataset.indicator = '';
    }
    const size = new root.ResizeObserver(position);
    size.observe(tabs);
    controls.forEach(control => size.observe(control));
    new root.MutationObserver(position).observe(tabs, {
      subtree: true, attributes: true, attributeFilter: ['aria-selected', 'hidden'],
    });
    position();
  }

  function revealCanvas(panels) {
    const list = (panels || []).filter(Boolean);
    list.forEach(panel => panel.classList.remove('studio-canvas-reveal'));
    if (root.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    for (const panel of list) {
      if (panel.hidden || panel.dataset?.tabInactive === 'true') continue;
      // Findings and Evidence can reuse the same panel between selections.
      void panel.offsetWidth;
      panel.classList.add('studio-canvas-reveal');
    }
  }

  function addContext(entry) {
    return contextController?.add(entry);
  }

  function button(text, action) {
    const control = node('button', text);
    control.type = 'button';
    control.className = 'secondary';
    control.onclick = action;
    return control;
  }

  function section(parent, title, className = 'studio-session-card') {
    const card = node('section');
    card.className = className;
    if (title) card.append(node('h3', title));
    parent.append(card);
    return card;
  }

  function disclosure(title, ...content) {
    const details = node('details');
    details.className = 'studio-disclosure';
    details.append(node('summary', title), ...content);
    return details;
  }

  function pill(state, text = label(state)) {
    const badge = node('span', text);
    badge.className = 'studio-status';
    badge.setAttribute('data-status', state);
    return badge;
  }

  function renderSessionRail(host, sessions, selectedId, open) {
    const expanded = host.querySelector?.('.studio-session-history')?.open;
    host.replaceChildren();
    const plugins = (sessions || []).filter(item => item.origin === 'plugin' &&
      /^[a-f0-9]{32}$/.test(item.session_id));
    host.hidden = plugins.length === 0;
    if (host.hidden) return;
    host.append(node('h3', 'Plugin sessions'));
    const seen = new Set(), previous = node('div');
    for (const item of plugins) {
      const entry = button(null, () => open(item.session_id));
      entry.className = 'studio-session-entry';
      entry.setAttribute('aria-current', String(item.session_id === selectedId));
      const name = item.objective?.trim() || item.dataset_label || 'Research session';
      const title = node('strong', name);
      title.className = 'studio-session-name';
      entry.title = [name, item.dataset_label === name ? '' : item.dataset_label].filter(Boolean).join(' · ');
      entry.append(title, pill(item.status, humanize(item.status).replace(/^./, first => first.toUpperCase())));
      const key = item.objective?.trim() && item.dataset_label
        ? JSON.stringify([name.toLowerCase().replace(/[.!?]$/, ''), item.dataset_label]) : null;
      if (key && seen.has(key) && item.session_id !== selectedId) previous.append(entry);
      else host.append(entry);
      if (key) seen.add(key);
    }
    if (previous.children.length) {
      const earlier = disclosure('Earlier sessions', previous);
      earlier.className += ' studio-session-history';
      earlier.open = expanded === true;
      host.append(earlier);
    }
  }

  function unescapeMarkdown(value) {
    return String(value || '')
      .replace(/\\([\\`*_{}[\]()#+|>~])/g, '$1')
      .replaceAll('&lt;', '<')
      .replaceAll('&gt;', '>')
      .replaceAll('&amp;', '&');
  }

  function markdown(text) {
    const body = node('div');
    body.className = 'studio-markdown';
    const textNode = value => typeof root.document.createTextNode === 'function'
      ? root.document.createTextNode(value)
      : node('span', value);
    const inline = (target, value) => {
      const pattern = /\\([\\`*_{}[\]()#+|>~])|`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\(([^)\s]+)\)|\*([^*\s][^*\n]*?)\*/g;
      let last = 0, plain = '', match;
      const flushPlain = () => {
        if (plain) { target.append(textNode(plain)); plain = ''; }
      };
      while ((match = pattern.exec(value)) !== null) {
        if (match.index > last)
          plain += unescapeMarkdown(value.slice(last, match.index));
        if (match[1] !== undefined) plain += match[1];
        else if (match[4] !== undefined) plain += unescapeMarkdown(match[4]);
        else {
          flushPlain();
          if (match[2] !== undefined) target.append(node('code', match[2]));
          else if (match[3] !== undefined) target.append(node('strong', unescapeMarkdown(match[3])));
          else if (match[6] !== undefined) target.append(node('em', unescapeMarkdown(match[6])));
        }
        last = pattern.lastIndex;
      }
      if (last < value.length)
        plain += unescapeMarkdown(value.slice(last));
      flushPlain();
      return target;
    };
    const splitRow = line => line.trim().replace(/^\|/, '').replace(/\|$/, '')
      .replaceAll('\\|', '\u0000').split('|')
      .map(cell => unescapeMarkdown(cell.replaceAll('\u0000', '\\|').trim()));
    const dividerRow = /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/;
    const lines = String(text || '').slice(0, 65536).split(/\r?\n/);
    let paragraph = [], list = null, listTag = null, code = null;
    const flush = () => {
      if (paragraph.length) body.append(inline(node('p'), paragraph.join(' ')));
      paragraph = [];
    };
    const closeList = () => { list = null; listTag = null; };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (/^```/.test(line)) {
        flush(); closeList();
        if (code !== null) body.append(node('pre', code.join('\n')));
        code = code === null ? [] : null;
      } else if (code !== null) code.push(line);
      else if (/^#{1,6}\s/.test(line)) {
        flush(); closeList();
        const [marks, title] = line.match(/^(#+)\s*(.*)$/).slice(1);
        const tag = marks.length >= 4 ? 'h6' : marks.length === 3 ? 'h5' : 'h4';
        body.append(inline(node(tag), title));
      } else if (line.includes('|') && i + 1 < lines.length && dividerRow.test(lines[i + 1])) {
        flush(); closeList();
        const headers = splitRow(line);
        const rows = [];
        i += 2;
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
          rows.push(splitRow(lines[i]));
          i++;
        }
        i--;
        if (headers.length && rows.length) body.append(tableView(headers, rows, 'Summary table'));
      } else if (/^\s*[-*]\s/.test(line)) {
        flush();
        if (!list || listTag !== 'ul') { list = node('ul'); listTag = 'ul'; body.append(list); }
        list.append(inline(node('li'), line.replace(/^\s*[-*]\s+/, '')));
      } else if (/^\s*\d+\.\s/.test(line)) {
        flush();
        if (!list || listTag !== 'ol') { list = node('ol'); listTag = 'ol'; body.append(list); }
        list.append(inline(node('li'), line.replace(/^\s*\d+\.\s+/, '')));
      } else if (!line.trim()) {
        flush(); closeList();
      } else {
        closeList();
        paragraph.push(line.trim());
      }
    }
    flush();
    if (code?.length) body.append(node('pre', code.join('\n')));
    return body;
  }

  const asList = value => Array.isArray(value) ? value : [];
  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return '—';
    if (bytes < 1024) return `${Math.round(bytes)} B`;
    const units = ['KB', 'MB', 'GB', 'TB'];
    let val = bytes / 1024, idx = 0;
    while (val >= 1024 && idx < units.length - 1) { val /= 1024; idx++; }
    return `${val >= 10 ? val.toFixed(1) : val.toFixed(2)} ${units[idx]}`;
  }
  const cellText = (value, rawInteger = false) => {
    if (typeof value === 'boolean') return value ? 'Yes' : 'No';
    if (typeof value === 'number' && Number.isFinite(value)) {
      if (Number.isSafeInteger(value)) {
        return rawInteger ? String(value) : new Intl.NumberFormat().format(value);
      }
      if (value !== 0 && Math.abs(value) < 0.001) return value.toExponential(2);
      return new Intl.NumberFormat(undefined, {maximumFractionDigits: 3}).format(value);
    }
    return typeof value === 'string' ? value : '—';
  };
  const humanize = value => label(value || '').replaceAll('-', ' ');
  const sentenceCase = value => {
    const text = humanize(value).trim();
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : '';
  };
  const headerOverrides = {
    'Posterior inclusion probability': 'PIP',
    facet: 'Panel', panel: 'Panel', group: 'Group', stage: 'Stage',
    series: 'Series', category: 'Category', value: 'Value', effect: 'Effect',
    estimate: 'Estimate', count: 'Count', fraction: 'Fraction', proportion: 'Proportion',
    mean: 'Mean', median: 'Median', min: 'Min', q1: 'Q1', q3: 'Q3', max: 'Max',
    gene: 'Gene', gene_symbol: 'Gene', gene_id: 'Gene ID',
    log2fc: 'Log2 FC', logfc: 'Log2 FC', log2foldchange: 'Log2 FC',
    p_value: 'p-value', pvalue: 'p-value', q_value: 'BH q-value',
    padj: 'BH q-value', bh_q: 'BH q-value', fdr: 'FDR',
    ci_lower: 'CI lower', lower: 'Lower', ci_upper: 'CI upper', upper: 'Upper',
  };
  const columnLabel = item => {
    const key = String(item || '');
    if (Object.hasOwn(headerOverrides, key)) return headerOverrides[key];
    const low = key.toLowerCase();
    if (Object.hasOwn(headerOverrides, low)) return headerOverrides[low];
    return /^[a-z0-9_ -]+$/.test(key) ? sentenceCase(key) : key;
  };
  const scientificTermMap = {
    count_1_raw_counts: 'Raw counts (COUNT-1)',
    expression_matrix: 'Expression matrix',
    derived_summary: 'Derived summary',
    plot_sidecar: 'Numeric plot sidecar',
    tier2_exploratory_code: 'Exploratory script',
    exploratory_code: 'Exploratory script',
    provisional_exploratory: 'Provisional (exploratory)',
    outcome_recorded: 'Outcome recorded',
    supported_confirmatory: 'Supported (confiratory)',
    no_significant_finding: 'No significant finding',
    scientific_refusal: 'Refused (design/data limit)',
    awaiting_information: 'Awaiting information',
    primary_cohort: 'Primary cohort',
    exploratory: 'Exploratory',
    confirmatory: 'Confirmatory',
  };
  function scientificTermLabel(value) {
    if (typeof value !== 'string' || !value.trim()) return value || '';
    const trimmed = value.trim();
    if (Object.hasOwn(scientificTermMap, trimmed)) return scientificTermMap[trimmed];
    return sentenceCase(trimmed);
  }
  function evidenceTierCode(tier) {
    if (tier === 'L1_execution_verified' || tier === 'L1') return 'L1';
    if (tier === 'L2_statistically_calibrated' || tier === 'L2') return 'L2';
    if (tier === 'L3_scientifically_supported' || tier === 'L3') return 'L3';
    if (tier === 'L4') return 'L4';
    return null;
  }
  function evidenceTierLabel(tier) {
    const code = evidenceTierCode(tier);
    if (code === 'L1') return 'Exploratory (L1 of 4)';
    if (code === 'L2') return 'Statistically calibrated (L2 of 4)';
    if (code === 'L3') return 'Independently replicated (L3 of 4)';
    if (tier === 'none') return 'Not yet evaluated';
    return sentenceCase(tier || 'Not evaluated');
  }
  function evidenceTierScope(tier) {
    const code = evidenceTierCode(tier);
    if (code === 'L1') {
      return 'Exploratory evidence (L1 of 4): scripts, tables, and figures are verified against the input files. Population-level or causal claims still require independent biological replicates and a prespecified confirmatory analysis (L2/L3).';
    }
    if (code === 'L2') {
      return 'Statistically calibrated (L2 of 4): quantitative calibration checks passed for the tested design. External generalization still requires independent biological replication (L3).';
    }
    if (code === 'L3') {
      return 'Independently replicated (L3 of 4): supported by independent scientific assessment and biological replication. Clinical use remains disabled pending clinical validation (L4).';
    }
    return 'Execution evidence recorded; independent biological replication and a prespecified confirmatory analysis are required before confirmatory or clinical claims.';
  }
  function evidenceTierLadder(activeTier) {
    const activeCode = evidenceTierCode(activeTier);
    const levels = [
      ['L1', 'L1 · Exploratory (reproducible run)', 'Scripts, tables, and figures ran cleanly and match the verified input files. Supports descriptive and exploratory findings.'],
      ['L2', 'L2 · Statistically calibrated', 'Prespecified inferential analysis passed statistical calibration and independent design review within the tested cohort.'],
      ['L3', 'L3 · Independently replicated', 'Findings corroborated by independent biological replication or orthogonal validation.'],
      ['L4', 'L4 · Clinically validated', 'Qualified clinical validation and approval (permanently disabled in this research studio).'],
    ];
    const list = node('ol');
    list.className = 'studio-tier-list';
    for (const [code, heading, detail] of levels) {
      const item = node('li');
      if (code === activeCode) item.dataset.current = 'true';
      const title = node('strong', heading + (code === activeCode ? ' (current)' : ''));
      const desc = node('span', detail);
      item.append(title, desc);
      list.append(item);
    }
    const ladder = disclosure('About evidence levels (L1–L4)', list);
    ladder.className += ' studio-tier-legend';
    return ladder;
  }
  const verifiedTable = table => table && typeof table.caption === 'string' &&
    asList(table.columns).length && asList(table.rows).some(Array.isArray);
  const metricView = new WeakMap();

  function metricsView(items, animate) {
    const grid = node('div');
    grid.className = 'studio-session-kpis';
    const integers = new Intl.NumberFormat();
    for (const [title, value, suffix = ''] of items) {
      const tile = node('div'), amount = node('strong');
      const format = count => (Number.isSafeInteger(count) ? integers.format(count) : cellText(count)) + suffix;
      if (animate && Number.isSafeInteger(value) && value > 0 && root.requestAnimationFrame &&
          root.matchMedia?.('(prefers-reduced-motion: no-preference)').matches) {
        const exact = node('span', format(value));
        exact.className = 'studio-kpi-final';
        const visual = node('span', format(value));
        visual.setAttribute('aria-hidden', 'true');
        amount.append(exact, visual);
        let start;
        const frame = now => {
          if (!visual.isConnected) return;
          start ??= now;
          const progress = Math.min(1, (now - start) / 300);
          visual.textContent = format(Math.round(value * (1 - (1 - progress) ** 3)));
          if (progress < 1) root.requestAnimationFrame(frame);
        };
        root.requestAnimationFrame(frame);
      } else amount.textContent = format(value);
      tile.append(node('span', title), amount);
      grid.append(tile);
    }
    return grid;
  }

  function retainedFigures(view) {
    return asList(view.retained_comparison?.figures).filter(figure => {
      if (typeof figure?.title !== 'string' || typeof figure.download_path !== 'string') return false;
      const route = /^\/api\/scientific\/adaptive\/([a-f0-9]{32})\/comparison\/[a-f0-9]{64}\.png$/.exec(figure.download_path);
      return route !== null && route[0] === figure.download_path && route[1] === view.session_id;
    });
  }

  function retainedFigureCards(host, view, options) {
    const entries = retainedFigures(view).map(figure => {
      const typed = /^\/api\/scientific\/adaptive\/([a-f0-9]{32})\/comparison\/[a-f0-9]{64}\/plotly$/
        .exec(figure.plotly_path || '');
      const plotly = typed && typed[0] === figure.plotly_path && typed[1] === view.session_id
        ? figure.plotly_path : null;
      return {figure, plotly};
    });
    entries.sort((a, b) => Number(Boolean(b.plotly)) - Number(Boolean(a.plotly)));
    for (const {figure, plotly} of entries) {
      verifiedFigure(host, figure.title, figure.download_path, 'image/png', options, plotly);
    }
  }

  function handoffView(tab, view) {
    if (tab !== 'workflows' || !view.plugin_linked) return tab;
    if (asList(view.control_plane?.plans).some(plan =>
        ['awaiting_review', 'awaiting_approval', 'awaiting_offline', 'approved',
          'blocked', 'queued', 'running'].includes(plan.status))) return tab;
    if (privatePlans(view).some(plan =>
        ['awaiting_review', 'blocked', 'queued', 'running'].includes(plan.status))) return tab;
    return retainedFigures(view).length || (
      view.shared_motor_umap?.status === 'completed' && motorArtifact(view, 'umap')
    ) ? 'figures' : tab;
  }

  const rawIntColRe = /^(?:seed|plan[_ ]?id|run[_ ]?id|exit[_ ]?code|year|revision|port)$/i;
  const rawIntRowRe = /^(?:seed|year|revision|port|exit[_ ]?code)$/i;

  function renderTableCell(column, value, index, row) {
    const rowHeader = index === 0 && typeof value === 'string' &&
      !/^(?:value|rate|count|cells|p-value|q-value|coefficient|percentage|fraction|%|#)\b/i.test(column);
    const cell = node(rowHeader ? 'th' : 'td');
    if (rowHeader) cell.scope = 'row';
    const genomic = /^(?:gene(?:[ _-](?:id|symbol))?|geneid|symbol|ensembl(?:[ _-]id)?)$/i.test(column);
    if (typeof value === 'string' && (genomic || digest(value))) {
      const badge = node('code', value);
      badge.className = 'studio-mono';
      cell.append(badge);
    } else if (value != null && typeof value === 'object' && typeof value.tagName === 'string') {
      cell.append(value);
    } else {
      const keepRawInt = rawIntColRe.test(String(column || '')) ||
        (index > 0 && rawIntRowRe.test(String(row?.[0] || '').trim()));
      cell.textContent = cellText(value, keepRawInt);
      if (typeof value === 'number') {
        cell.className = 'studio-number';
        cell.title = String(value);
      }
    }
    return cell;
  }

  function tableView(columns, rows, title) {
    const wrap = node('div');
    const kvFirst = new Set([
      'Field', 'Alternative explanation', 'Receipt field', 'Setting',
      'Analysis step', 'Input', 'Dataset',
    ]);
    wrap.className = columns.length >= 2 && kvFirst.has(String(columns[0]))
      ? 'studio-table-scroll is-kv' : 'studio-table-scroll';
    wrap.tabIndex = 0;
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', title);
    const table = node('table'), head = node('thead'), body = node('tbody'), header = node('tr');
    table.setAttribute('aria-label', title);
    for (const item of columns) {
      const cell = node('th', columnLabel(item));
      cell.scope = 'col';
      header.append(cell);
    }
    head.append(header);
    for (const row of rows.filter(Array.isArray)) {
      const tr = node('tr');
      columns.forEach((column, index) => tr.append(renderTableCell(column, row[index], index, row)));
      body.append(tr);
    }
    table.append(head, body);
    wrap.append(table);
    return wrap;
  }

  function csvSafeCell(value) {
    if (value == null) return '';
    if (typeof value === 'number' || typeof value === 'boolean') return String(value);
    let str = String(value);
    if (/^[=+\-@\t\r]/.test(str)) str = "'" + str;
    return /[",\r\n]/.test(str) ? '"' + str.replaceAll('"', '""') + '"' : str;
  }

  function tsvSafeCell(value) {
    if (value == null) return '';
    if (typeof value === 'number' || typeof value === 'boolean') return String(value);
    let str = String(value).replace(/[\t\r\n]+/g, ' ');
    if (/^[=+\-@]/.test(str)) str = "'" + str;
    return str;
  }

  function interactiveTableView(columns, rows, title, {totalRows} = {}) {
    const cleanRows = rows.filter(Array.isArray);
    if (!cleanRows.length) return tableView(columns, cleanRows, title);
    const container = node('div');
    const toolbar = node('div');
    toolbar.className = 'studio-table-toolbar';
    const search = node('input');
    search.type = 'search';
    search.className = 'studio-table-search';
    search.placeholder = 'Filter rows…';
    search.setAttribute('aria-label', 'Filter ' + (title || 'table'));
    const countLabel = node('span');
    countLabel.className = 'studio-table-count';
    const slugBase = String(title || 'table').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'table';
    const exportBtn = button('Download CSV', () => {
      const csvLines = [
        columns.map(c => csvSafeCell(columnLabel(c))).join(','),
        ...currentRows().map(row => columns.map((_, i) => csvSafeCell(row[i])).join(',')),
      ];
      downloadStudioBlob(new Blob([csvLines.join('\n') + '\n'], {type: 'text/csv;charset=utf-8'}), slugBase + '.csv');
    });
    const exportTsvBtn = button('Download TSV', () => {
      const tsvLines = [
        columns.map(c => tsvSafeCell(columnLabel(c))).join('\t'),
        ...currentRows().map(row => columns.map((_, i) => tsvSafeCell(row[i])).join('\t')),
      ];
      downloadStudioBlob(new Blob([tsvLines.join('\n') + '\n'], {type: 'text/tab-separated-values;charset=utf-8'}), slugBase + '.tsv');
    });
    toolbar.append(search, countLabel, exportBtn, exportTsvBtn);

    const wrap = node('div');
    wrap.className = 'studio-table-scroll';
    wrap.tabIndex = 0;
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', title);
    const table = node('table'), head = node('thead'), body = node('tbody'), header = node('tr');
    table.setAttribute('aria-label', title);

    let filterQuery = '';
    let sortCol = -1;
    let sortDir = 0;

    const currentRows = () => {
      const q = filterQuery.trim().toLowerCase();
      let filtered = q
        ? cleanRows.filter(row => row.some(cell => String(cell ?? '').toLowerCase().includes(q)))
        : cleanRows.slice();
      if (sortCol >= 0 && sortDir !== 0) {
        filtered.sort((a, b) => {
          const av = a[sortCol], bv = b[sortCol];
          const aNull = av == null || av === '';
          const bNull = bv == null || bv === '';
          if (aNull && bNull) return 0;
          if (aNull) return 1;
          if (bNull) return -1;
          let cmp = 0;
          if (typeof av === 'number' && typeof bv === 'number') cmp = av - bv;
          else cmp = String(av).localeCompare(String(bv), undefined, {numeric: true, sensitivity: 'base'});
          return sortDir * cmp;
        });
      }
      return filtered;
    };

    const headerButtons = columns.map((item, idx) => {
      const th = node('th');
      th.scope = 'col';
      const btn = node('button', columnLabel(item));
      btn.type = 'button';
      btn.className = 'studio-sort-btn';
      btn.onclick = () => {
        if (sortCol === idx) {
          sortDir = sortDir === 1 ? -1 : sortDir === -1 ? 0 : 1;
          if (sortDir === 0) sortCol = -1;
        } else {
          sortCol = idx;
          sortDir = 1;
        }
        renderRows();
      };
      th.append(btn);
      header.append(th);
      return {th, btn, label: columnLabel(item)};
    });

    function renderRows() {
      const shown = currentRows();
      headerButtons.forEach(({th, btn, label: lbl}, idx) => {
        const dir = sortCol === idx ? sortDir : 0;
        th.setAttribute('aria-sort', dir === 1 ? 'ascending' : dir === -1 ? 'descending' : 'none');
        btn.textContent = lbl + (dir === 1 ? ' ↑' : dir === -1 ? ' ↓' : '');
      });
      const trs = shown.map(row => {
        const tr = node('tr');
        columns.forEach((column, index) => tr.append(renderTableCell(column, row[index], index, row)));
        return tr;
      });
      body.replaceChildren(...trs);
      const total = Number.isSafeInteger(totalRows) && totalRows > cleanRows.length ? totalRows : cleanRows.length;
      countLabel.textContent = shown.length === cleanRows.length && total === cleanRows.length
        ? `${cleanRows.length} rows`
        : total > cleanRows.length
          ? `Showing ${shown.length} of ${cleanRows.length} (${total} total rows)`
          : `Showing ${shown.length} of ${cleanRows.length} rows`;
    }

    search.oninput = () => {
      filterQuery = search.value || '';
      renderRows();
    };
    head.append(header);
    table.append(head, body);
    wrap.append(table);
    container.append(toolbar, wrap);
    renderRows();
    return container;
  }

  function retainedComparison(host, tab, view, options) {
    const comparison = view.retained_comparison;
    if (tab === 'overview') {
      const panel = section(host, comparison.title);
      const stages = asList(comparison.stages);
      const cellCount = stages.reduce((total, stage) => total + stage.cells, 0);
      panel.append(node('p', `${cellCount.toLocaleString()} cells across ${stages.length} datasets.`),
        disclosure('Input datasets', tableView(['Stage', 'Dataset', 'Cells'], stages
          .map(({label, dataset, cells}) => [label, dataset, cells]), 'Comparison datasets')));
      const captions = asList(comparison.tables).filter(verifiedTable).map(table => table.caption);
      if (captions.length) panel.append(node('p', 'Recorded comparisons: ' + captions.join(' · ') + '.'));
      if (asList(comparison.limitations).length)
        panel.append(node('p', comparison.limitations[0]));
      const links = node('div');
      links.className = 'studio-result-actions';
      links.append(button('View findings', () => options.navigate?.('findings')),
        button('View workflow', () => options.navigate?.('workflows')),
        button('View figures', () => options.navigate?.('figures')));
      panel.append(links);
      return;
    }
    if (tab === 'figures') {
      retainedFigureCards(host, view, options);
    }
    const tables = asList(comparison.tables).filter(verifiedTable);
    for (const table of tables) {
      const values = tableView(table.columns, table.rows, table.caption);
      if (tab === 'figures') host.append(disclosure(table.caption, values));
      else section(host, table.caption).append(values);
    }
    if (tab === 'findings' && asList(comparison.limitations).length) {
      section(host, 'Interpretation').append(...comparison.limitations.map(note => node('p', note)));
    }
  }

  const workflowStatus = {
    awaiting_review: 'Awaiting local approval', awaiting_approval: 'Awaiting approval',
    awaiting_offline: 'Awaiting offline Studio', approved: 'Approved',
    queued: 'Queued', running: 'Running',
    completed: 'Completed', failed: 'Failed', interrupted: 'Interrupted',
    cancelled: 'Cancelled', blocked: 'Blocked', unavailable: 'Unavailable',
  };
  const motorProgress = {
    verifying_inputs: 'Verifying the three frozen input files.',
    fitting_shared_umap: 'Fitting the shared UMAP and making the marker plot.',
    verifying_outputs: 'Verifying and saving the figures and tables.',
  };
  const motorArtifacts = {
    umap: ['Shared UMAP', 'image/png', 'shared_motor_umap.png'],
    markers: ['Motor-state marker expression', 'image/png', 'motor_state_markers.png'],
    coordinates: ['UMAP coordinates', 'text/csv', 'coordinates.csv'],
    composition: ['stage composition', 'text/csv', 'composition.csv'],
    parameters: ['analysis parameters', 'application/json', 'parameters.json'],
  };
  const motorGallery = new WeakMap();
  const motorLimits = [
    'State counts use the supplied cell annotations. They describe captured cells.',
    'Batch labels are nested within stage, and embryo-level replication is unverified.',
    'Lineage transitions and embryo-level changes in abundance require independent evidence.',
  ];

  function motorArtifact(view, kind) {
    const item = view.shared_motor_umap?.artifacts?.[kind];
    if (!digest(item?.sha256) || !/^[a-f0-9]{32}$/.test(view.session_id || '')) return null;
    const url = '/api/scientific/adaptive/' + view.session_id + '/motor-umap/' + kind + '/' + item.sha256;
    return item.url === url ? url : null;
  }

  function localApproval(panel, caption, launch, failure) {
    const field = node('label'), consent = node('input');
    field.className = 'check';
    consent.type = 'checkbox';
    consent.setAttribute('aria-label', 'Allow local execution for this plan');
    field.append(consent, node('span', 'Allow local execution for this plan'));
    const note = node('p');
    note.setAttribute('role', 'status');
    const run = button(caption, async () => {
      if (!consent.checked || run.disabled) return;
      run.disabled = true;
      consent.disabled = true;
      try {
        await launch();
      } catch (error) {
        note.textContent = error.message || failure;
        consent.disabled = false;
        run.disabled = !consent.checked;
      }
    });
    run.disabled = true;
    consent.onchange = () => { run.disabled = !consent.checked; };
    panel.append(field, run, note);
  }

  function motorWorkflow(host, view, {readOnly, launch, navigate}) {
    const workflow = view.shared_motor_umap;
    const panel = section(host, 'Shared motor-neuron UMAP');
    panel.append(pill(workflow.status, workflowStatus[workflow.status] || 'Unavailable'));
    if (workflow.status === 'completed') {
      const stages = asList(workflow.stages);
      const inputs = asList(workflow.inputs);
      const percent = new Intl.NumberFormat(undefined, {style: 'percent', maximumFractionDigits: 1});
      const captured = inputs.length && inputs.every(input => Number.isSafeInteger(input.cells))
        ? inputs.reduce((total, input) => total + input.cells, 0) : null;
      const totals = [['Captured cells', captured], ['Cells mapped', workflow.cells],
        ['Genes used for PCA', workflow.features]].filter(([, value]) => Number.isSafeInteger(value));
      if (totals.length) panel.append(metricsView(totals, false));
      if (inputs.length) panel.append(tableView(
        ['Stage', 'Input file', 'All captured cells', 'Cells mapped', 'Share mapped'],
        inputs.map(({name, cells}, i) => {
          const selected = stages[i]?.motor_cells;
          const share = Number.isFinite(selected) && cells > 0 && selected <= cells
            ? percent.format(selected / cells) : '—';
          return [stages[i]?.stage, name, cells, selected, share];
        }), 'Inputs and selection',
      ));
      motorCompletedMethod(panel, workflow);
      const files = Object.entries(motorArtifacts).filter(([kind]) => motorArtifact(view, kind));
      if (files.length) {
        const list = node('ul');
        list.className = 'studio-workflow-outputs';
        for (const [kind, [title, , filename]] of files) {
          const item = node('li');
          const checksum = workflow.artifacts[kind].sha256;
          item.append(node('span', filename), digestButton('Inspect ' + title, checksum, {
            artifact_sha256: checksum, step_id: 'Shared motor-neuron UMAP',
            delivery_status: 'verified',
          }));
          list.append(item);
        }
        panel.append(disclosure('Verified outputs', list));
      }
      if (navigate) panel.append(button('View figures', navigate));
      return;
    }
    if (workflow.error) panel.append(node('p', workflow.error));
    if (workflow.status === 'queued' || workflow.status === 'running') {
      panel.append(node('p', motorProgress[workflow.progress] ||
        'The DevHarness plugin is running this workflow locally.'));
      return;
    }
    if (workflow.status !== 'awaiting_review') return;
    panel.append(node('p', 'Fit one UMAP across the e09, e10 and e11 cells with motor-neuron or motor-neuroblast annotations.'));
    const inputs = asList(workflow.inputs);
    if (inputs.length) {
      const rows = inputs.map(({name, cells}, i) => [['e09', 'e10', 'e11'][i], name, cells]);
      panel.append(tableView(['Stage', 'Input file', 'Cells'], rows, 'Frozen inputs'));
    }
    const settings = workflow.parameters;
    if (settings) panel.append(disclosure('Run settings', tableView(
      ['Stage column', 'Annotation column', 'Counts layer'],
      [[settings.stage_column, settings.label_column, settings.counts_layer]], 'Frozen settings',
    )));
    if (workflow.can_run !== true || readOnly || !launch) {
      panel.append(node('p', 'Local execution is unavailable in this Studio workspace.'));
      return;
    }
    localApproval(panel, 'Approve and run shared UMAP', launch, 'Studio could not start the shared UMAP.');
  }

  function privatePlans(view) {
    return asList(view?.private_workflow?.plans).filter(plan =>
      /^[a-f0-9]{32}$/.test(plan?.plan_id || '') && digest(plan.plan_sha256) &&
      typeof plan.operation === 'string' && plan.plan_id !== view.shared_motor_umap?.plan_id);
  }

  function verifiedPrivateRun(plan) {
    return plan.status === 'completed' && digest(plan.graph_execution?.receipt_sha256);
  }

  function exploratoryAuthoring(host, inputs, freeze) {
    const panel = section(host, 'Exploratory script');
    const form = node('details');
    form.append(node('summary', 'Prepare a local run'));
    panel.append(form);
    form.append(tableView(['Available input', 'SHA-256'], inputs.map(i => [i.name, i.sha256]), 'Private inputs'));
    const field = (title, control) => {
      const label = node('label', title);
      label.append(control);
      form.append(label);
      return control;
    };
    const mode = field('Script source', node('select'));
    for (const [value, title] of [['python', 'Local Python'], ['r', 'Local R'], ['template', 'Tested template']]) {
      const option = node('option', title);
      option.value = value;
      mode.append(option);
    }
    const source = field('Source code', node('textarea'));
    source.rows = 8;
    const templateId = field('Public or synthetic plan ID', node('input'));
    const templateSha = field('Tested plan SHA-256', node('input'));
    const options = field('Input bindings and run settings (JSON)', node('textarea'));
    options.rows = 12;
    const common = {step_name: 'Exploratory analysis', input_bindings: {data: inputs[0].sha256}, parameters: {}};
    function changeMode() {
      const template = mode.value === 'template';
      source.parentElement.hidden = template;
      templateId.parentElement.hidden = templateSha.parentElement.hidden = !template;
      options.value = JSON.stringify(template ? common : {...common,
        resource_profile: {cpus: 1, memory_mb: 1024, pids_limit: 128, timeout_sec: 300, max_output_bytes: 67108864},
        expected_outputs: {out: {artifact_type: 'json', path: '/outputs/out.json', required: true}},
      }, null, 2);
    }
    mode.addEventListener('change', changeMode);
    changeMode();
    const button = node('button', 'Freeze for review');
    button.type = 'button';
    const feedback = node('p');
    feedback.setAttribute('role', 'status');
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        const settings = JSON.parse(options.value);
        await freeze(mode.value === 'template'
          ? {...settings, template: {plan_id: templateId.value.trim(), plan_sha256: templateSha.value.trim()}}
          : {...settings, base_image_id: mode.value === 'r' ? 'devharness-explore-r' : 'devharness-explore-py',
            source_code: source.value});
      } catch (error) {
        feedback.textContent = error.message || 'The script could not be frozen.';
      } finally { button.disabled = false; }
    });
    form.append(button, feedback);
  }

  function privateWorkflow(host, view, {readOnly, launch, review: readScript, preview, freeze}) {
    const plans = privatePlans(view);
    const inputs = asList(view?.private_workflow?.authoring_inputs);
    if (inputs.length && !readOnly && freeze) exploratoryAuthoring(host, inputs, freeze);
    for (const plan of plans) {
      const operation = humanize(plan.operation) || 'Analysis';
      const panel = section(host, operation[0].toUpperCase() + operation.slice(1));
      const unverified = plan.status === 'completed' && !verifiedPrivateRun(plan);
      const state = unverified ? 'unavailable' : plan.status;
      panel.append(pill(state, workflowStatus[state] || 'Unavailable'));
      if (typeof plan.objective === 'string' && plan.objective)
        panel.append(node('p', plan.objective));
      if (plan.error || unverified) panel.append(node('p',
        humanize(plan.error || 'verified_receipt_unavailable')));
      const review = disclosure('Frozen plan', tableView(['Plan ID', 'Plan SHA-256'],
        [[plan.plan_id, plan.plan_sha256]], 'Frozen plan'));
      if (plan.operation === 'registered_exploratory' && readScript) {
        const inspect = node('button', 'Review script, bindings and limits');
        const content = node('pre');
        inspect.type = 'button';
        inspect.addEventListener('click', async () => {
          try {
            const {script, ...details} = await readScript(plan);
            content.textContent = JSON.stringify(details, null, 2) + '\n\n' + script;
          } catch (error) { content.textContent = error.message || 'Script is unavailable.'; }
        });
        review.append(inspect, content);
      }
      const inputs = asList(plan.inputs).filter(item => typeof item?.name === 'string');
      if (inputs.length) review.append(tableView(['Input', 'Role'], inputs.map(item =>
        [item.name, humanize(item.role)]), 'Frozen inputs'));
      const settings = Object.entries(plan.parameters || {}).filter(([, value]) =>
        typeof value === 'string' || typeof value === 'boolean' || Number.isFinite(value));
      if (settings.length) review.append(tableView(['Parameter', 'Value'], settings.map(([key, value]) =>
        [humanize(key), value]), 'Frozen settings'));
      const dependencies = asList(plan.dependencies).filter(item =>
        /^[a-f0-9]{32}$/.test(item?.plan_id || '') && digest(item.plan_sha256));
      if (dependencies.length) review.append(tableView(['Prerequisite plan', 'Plan SHA-256'],
        dependencies.map(item => [item.plan_id, item.plan_sha256]), 'Frozen dependencies'));
      panel.append(review);
      if (verifiedPrivateRun(plan)) {
        const graph = plan.graph_execution;
        panel.append(digestButton('Inspect graph receipt', graph.receipt_sha256, {
          ...graph, artifact_sha256: graph.result_sha256, delivery_status: 'verified',
        }));
        for (const port of asList(plan.output_ports)) {
          if (!preview) break;
          const button = node('button', 'Inspect ' + port);
          button.type = 'button';
          const output = node('div');
          button.addEventListener('click', async () => {
            try {
              const {png, text, ...metadata} = await preview(plan, port);
              output.replaceChildren(node('pre', JSON.stringify(metadata, null, 2)));
              if (text !== undefined) output.append(node('pre', text));
              if (png) {
                const image = node('img');
                image.alt = port;
                image.src = 'data:image/png;base64,' + png;
                output.append(image);
              }
            } catch (error) { output.textContent = error.message || 'Output is unavailable.'; }
          });
          panel.append(button, output);
        }
      }
      if (state !== 'awaiting_review') continue;
      if (plan.can_run !== true || readOnly || !launch) {
        panel.append(node('p', 'Local execution is unavailable in this Studio workspace.'));
        continue;
      }
      localApproval(panel, 'Approve and run', () => launch(plan), 'Studio could not start the plan.');
    }
    return plans.length > 0 || Boolean(inputs.length && !readOnly && freeze);
  }

  function controlPlaneCodeBlock(source, ariaLabel) {
    const pre = node('pre');
    pre.className = 'studio-cp-source';
    pre.setAttribute('role', 'region');
    pre.setAttribute('aria-label', ariaLabel);
    pre.tabIndex = 0;
    pre.append(node('code', source));
    return pre;
  }

  function showApprovalPolicy(host, cp) {
    if (typeof cp?.auto_approve_tier2_public !== 'boolean') return;
    const mode = cp.approval_policy_status === 'unavailable' ? 'Approval policy unavailable' :
      cp.auto_approve_tier2_public ? 'Public exploratory auto-run: Active (offline container verified)' :
        'Manual per-plan approval';
    const note = node('p');
    note.className = 'field-note';
    note.append(node('strong', mode + '.'), node('span',
      ' Private and clinical data require manual approval; E5 confirmatory fits require Gate 1 review and explicit approval.'));
    host.append(note);
  }

  function publicBatch(cp) {
    if (cp?.approval_policy_status !== 'manual' || cp.auto_approve_tier2_public !== false ||
        cp.private !== false || cp.can_execute !== true) return [];
    const batch = asList(cp.public_exploration_batch);
    return batch.length >= 2 ? batch : [];
  }

  const epistemicLabels = {
    E0: 'Aim defined', E1: 'Inputs verified', E2: 'Exploration',
    E3: 'Sensitivity checks', E4: 'Benchmarking', E5: 'Confirmatory fit',
    E6: 'Results ready', DONE: 'Completed', E_ABSTAIN: 'Abstained',
  };

  function operationLabel(operation) {
    if (operation === 'tier2_exploratory_code') return 'Exploratory script';
    const text = humanize(operation || 'Frozen plan');
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  function controlPlaneWorkflow(host, view, {readOnly, approve, launch, approveBatch, navigate} = {}) {
    const cp = view?.control_plane;
    if (!cp || typeof cp !== 'object') return false;
    const summary = section(host, 'Governed investigation');
    const meta = node('div');
    meta.className = 'studio-cp-meta';
    meta.append(pill(cp.private ? 'private' : 'public', humanize(cp.classification || 'public')));
    if (typeof cp.epistemic_state === 'string' && cp.epistemic_state) {
      const stagePill = pill('recorded', epistemicLabels[cp.epistemic_state] || cp.epistemic_state);
      stagePill.title = 'State ' + cp.epistemic_state;
      meta.append(stagePill);
    }
    summary.append(meta);
    showApprovalPolicy(summary, cp);
    const custodyLine = [
      typeof cp.epistemic_state === 'string' && cp.epistemic_state && `Stage: ${epistemicLabels[cp.epistemic_state] || cp.epistemic_state} (${cp.epistemic_state})`,
      Number.isInteger(view.revision) && 'Revision ' + view.revision,
      'Clinical release: Disabled',
    ].filter(Boolean).join(' · ');
    const custodyNote = node('p', custodyLine);
    custodyNote.className = 'field-note';
    summary.append(custodyNote);
    const admittedInputs = asList(cp.inputs);
    if (admittedInputs.length) {
      const rows = admittedInputs.map(item => [
        item.name || item.artifact_id || 'Input',
        item.format ? String(item.format).toUpperCase() : '—',
        scientificTermLabel(item.kind || ''),
        Number.isSafeInteger(item.observations) ? item.observations : '—',
        Number.isSafeInteger(item.features) ? item.features : '—',
        digest(item.sha256)
          ? digestButton('SHA-256', item.sha256, {
            artifact_sha256: item.sha256, step_id: item.name || 'Admitted input', delivery_status: 'verified',
          })
          : '—',
      ]);
      summary.append(disclosure(`Admitted inputs (${admittedInputs.length})`,
        tableView(['Input', 'Format', 'Kind', 'Observations', 'Features', 'Digest'], rows, 'Admitted inputs')));
    }
    const aims = asList(cp.aims);
    if (aims.length) {
      summary.append(disclosure(`Research aims (${aims.length})`, tableView(
        ['Aim', 'Status', 'Stage', 'Evidence level'],
        aims.map(aim => [aim.question || aim.aim_id, scientificTermLabel(aim.status || ''),
          epistemicLabels[aim.epistemic_state] || aim.epistemic_state || '—',
          evidenceTierLabel(aim.claim_tier)]),
        'Research aims',
      )));
    }
    for (const hold of asList(view.open_review_holds)) {
      const prefix = hold?.status === 'flagged' ? 'Flagged review hold: ' : 'Open review hold: ';
      summary.append(node('p', prefix + asList(hold.scope).join(' · ')));
    }
    const plans = asList(cp.plans);
    if (!plans.length) {
      section(host, 'Frozen plans').append(node('p', 'No frozen analysis plans have been recorded for this session yet.'));
      return true;
    }
    const activeStates = new Set([
      'awaiting_review', 'awaiting_approval', 'awaiting_offline',
      'approved', 'queued', 'running', 'blocked',
    ]);
    const failedStates = new Set(['failed', 'cancelled', 'interrupted', 'aborted']);
    const activePlans = plans.filter(plan => activeStates.has(plan?.status));
    const completedPlans = plans.filter(plan => !activeStates.has(plan?.status) && !failedStates.has(plan?.status));
    const failedPlans = plans.filter(plan => failedStates.has(plan?.status));
    const ordered = [...activePlans, ...completedPlans, ...failedPlans];
    const batch = readOnly || !approveBatch ? [] : publicBatch(cp);
    const batchCard = ordered.find(plan => batch.some(ref =>
      ref.session_id === view.session_id && ref.plan_id === plan.plan_id && ref.plan_sha256 === plan.plan_sha256));
    let failedPanel = null;
    if (failedPlans.length) {
      failedPanel = disclosure(`Failed attempts & diagnostics (${failedPlans.length})`);
      failedPanel.open = !activePlans.length && !completedPlans.length;
    }
    for (const plan of ordered) {
      const opLabel = operationLabel(plan.operation);
      const shortId = plan.plan_id ? String(plan.plan_id).slice(0, 8) : '';
      const rawObjective = typeof plan.objective === 'string' ? plan.objective.trim() : '';
      const heading = rawObjective || (opLabel + (shortId ? ' · ' + shortId : ''));
      const targetHost = failedStates.has(plan?.status) && failedPanel ? failedPanel : host;
      const panel = section(targetHost, heading);
      const stateRow = node('div');
      stateRow.className = 'studio-cp-meta';
      stateRow.append(pill(plan.status, workflowStatus[plan.status] || humanize(plan.status)));
      const subtitleParts = [
        rawObjective && opLabel,
        plan.epistemic_purpose && scientificTermLabel(plan.epistemic_purpose),
        plan.branch_id && 'branch ' + plan.branch_id,
        rawObjective && shortId,
      ].filter(Boolean);
      if (subtitleParts.length) stateRow.append(node('span', subtitleParts.join(' · ')));
      panel.append(stateRow);
      if (plan.blocker || plan.error) {
        const notice = node('p', (plan.blocker ? 'Blocked: ' : 'Error: ') + humanize(plan.blocker || plan.error));
        notice.className = 'studio-cp-blocker';
        panel.append(notice);
      }
      if (plan.failure_diagnostics && typeof plan.failure_diagnostics === 'object') {
        const diag = plan.failure_diagnostics;
        const diagBlock = node('div');
        diagBlock.className = 'studio-cp-diagnostic';
        if (typeof diag.summary === 'string' && diag.summary) {
          diagBlock.append(node('p', diag.summary));
        }
        const metaParts = [
          diag.failure_kind && 'Kind: ' + humanize(diag.failure_kind),
          typeof diag.exit_code === 'number' && 'Exit code: ' + diag.exit_code,
          diag.oom_killed === true && 'OOMKilled: true',
          diag.timed_out === true && 'Timed out: true',
          typeof diag.signal === 'string' && diag.signal && 'Signal: ' + diag.signal,
          typeof diag.memory_limit_mb === 'number' && 'Memory limit: ' + diag.memory_limit_mb + ' MiB',
          typeof diag.timeout_sec === 'number' && 'Timeout: ' + diag.timeout_sec + 's',
          typeof diag.exception_type === 'string' && diag.exception_type && 'Exception: ' + diag.exception_type,
          typeof diag.unit_key === 'string' && diag.unit_key && 'Step: ' + diag.unit_key,
        ].filter(Boolean);
        if (metaParts.length) {
          const metaLine = node('div');
          metaLine.className = 'studio-cp-meta';
          metaParts.forEach((part, index) => {
            if (index > 0) metaLine.append(node('span', '·'));
            metaLine.append(node('span', part));
          });
          diagBlock.append(metaLine);
        }
        if (typeof diag.remediation === 'string' && diag.remediation) {
          diagBlock.append(node('p', 'Next step: ' + diag.remediation));
        }
        const outputParts = [
          Array.isArray(diag.expected_outputs)
            && 'Expected outputs: ' + (diag.expected_outputs.join(', ') || 'none'),
          Array.isArray(diag.observed_outputs)
            && 'Observed outputs: ' + (diag.observed_outputs.join(', ') || 'none'),
        ].filter(Boolean);
        if (outputParts.length) {
          diagBlock.append(node('p', outputParts.join(' · ')));
        }
        if (typeof diag.stderr_tail === 'string' && diag.stderr_tail) {
          diagBlock.append(disclosure(
            'Container stderr excerpt',
            controlPlaneCodeBlock(diag.stderr_tail, 'Container stderr excerpt'),
          ));
        }
        panel.append(diagBlock);
      }
      if (plan.approval && typeof plan.approval === 'object') {
        panel.append(node('p', 'Approved via ' + humanize(plan.approval.surface || 'studio') +
          (plan.approval.actor_id ? ' by ' + plan.approval.actor_id : '') + '.'));
      }
      if (['awaiting_review', 'awaiting_approval', 'approved'].includes(plan.status)) {
        const actions = node('div');
        actions.className = 'studio-result-actions';
        const feedback = node('p');
        feedback.setAttribute('role', 'status');
        const controls = [];
        const runAction = async (pendingText, action, fallbackError) => {
          for (const control of controls) control.disabled = true;
          feedback.textContent = pendingText;
          try {
            await action();
          } catch (error) {
            feedback.textContent = error?.message || fallbackError;
            for (const control of controls) control.disabled = false;
          }
        };
        if (readOnly) {
          panel.append(node('p', 'This workspace is read-only; approval and execution are unavailable.'));
        } else if (['awaiting_review', 'awaiting_approval'].includes(plan.status)) {
          if (plan.can_run === true && launch) {
            const approveRun = button('Approve and run', () => runAction(
              'Approving and starting run…', () => launch(plan), 'Studio could not approve and start the plan.',
            ));
            approveRun.className = '';
            approveRun.dataset.primary = 'true';
            approveRun.dataset.planId = plan.plan_id;
            controls.push(approveRun);
            actions.append(approveRun);
          }
          if (plan.can_approve === true && approve) {
            const approveOnly = button(plan.can_run === true && launch ? 'Approve only' : 'Approve plan', () => runAction(
              'Recording approval…', () => approve(plan), 'Studio could not record approval for the plan.',
            ));
            approveOnly.dataset.planId = plan.plan_id;
            controls.push(approveOnly);
            actions.append(approveOnly);
          }
          if (plan === batchCard) {
            const all = button(`Approve & Run All Pending (${batch.length})`, () => runAction(
              'Approving and starting the reviewed plans…', approveBatch, 'The batch could not be started.',
            ));
            controls.push(all);
            actions.append(all);
          }
          if (actions.children.length) {
            panel.append(actions, feedback);
          } else {
            panel.append(node('p', plan.blocker
              ? 'Resolve ' + humanize(plan.blocker) + ' before running.'
              : 'Approval or local execution is unavailable in this Studio session.'));
          }
        } else if (plan.status === 'approved') {
          if (plan.can_run === true && launch) {
            const start = button('Run approved plan', () => runAction(
              'Starting approved plan…', () => launch(plan), 'Studio could not start the approved plan.',
            ));
            start.className = '';
            start.dataset.primary = 'true';
            start.dataset.planId = plan.plan_id;
            controls.push(start);
            actions.append(start);
            panel.append(actions, feedback);
          } else {
            panel.append(node('p', 'Approved. Submit via submit_reviewed_run in Codex or enable local execution in Studio.'));
          }
        }
      } else if (['queued', 'running'].includes(plan.status)) {
        panel.append(node('p', plan.status === 'queued'
          ? 'Queued for local worker execution. Studio refreshes automatically…'
          : 'Running locally. Studio refreshes automatically…'));
        if (plan.progress?.total > 0) {
          const bar = node('progress');
          bar.max = plan.progress.total;
          bar.value = plan.progress.completed;
          bar.setAttribute('aria-label', 'Run progress');
          panel.append(bar);
        }
      }
      const code = plan.exploratory_code;
      if (code && typeof code.source_code === 'string' && code.source_code) {
        const pre = controlPlaneCodeBlock(code.source_code, 'Frozen script source');
        const toolbar = node('div');
        toolbar.className = 'studio-result-actions';
        toolbar.append(copyCode('Copy script', code.source_code, pre));
        if (digest(code.script_sha256)) {
          toolbar.append(digestButton('Script SHA-256', code.script_sha256, {
            artifact_sha256: code.script_sha256, step_id: plan.operation, delivery_status: 'verified',
          }));
        }
        const scriptPanel = disclosure(
          `Frozen script source (${code.language || 'python'})`, toolbar, pre,
        );
        scriptPanel.open = ['awaiting_review', 'approved'].includes(plan.status);
        panel.append(scriptPanel);
      }
      const details = disclosure('Frozen plan details');
      const identityRows = [
        ['Plan ID', plan.plan_id],
        ['Plan SHA-256', plan.plan_sha256],
      ];
      if (plan.runtime_pin?.oci_image_digest)
        identityRows.push(['Pinned OCI image', plan.runtime_pin.oci_image_digest]);
      details.append(tableView(['Field', 'Value'], identityRows, 'Frozen plan identity'));
      const planInputs = asList(plan.inputs);
      if (planInputs.length) {
        details.append(tableView(['Port', 'Input', 'Format', 'SHA-256'],
          planInputs.map(item => [item.port || item.role, item.name, item.format || item.file_type || '—', item.sha256 || '—']),
          'Frozen plan inputs'));
      }
      const expectedOutputs = asList(code?.expected_outputs);
      if (expectedOutputs.length) {
        details.append(tableView(['Port', 'Path', 'Kind'],
          expectedOutputs.map(item => [scientificTermLabel(item.port) || '—', item.path || '—', scientificTermLabel(item.kind) || '—']),
          'Expected outputs'));
      }
      const params = plan.kernel?.parameters || code?.parameters;
      const paramEntries = Object.entries(params || {});
      if (paramEntries.length) {
        details.append(tableView(['Parameter', 'Value'],
          paramEntries.map(([key, value]) => [columnLabel(key), typeof value === 'object' ? JSON.stringify(value) : value]),
          'Frozen parameters'));
      }
      const deps = asList(plan.depends_on);
      if (deps.length) {
        details.append(tableView(['Prerequisite plan', 'Plan SHA-256'],
          deps.map(item => [item.plan_id, item.plan_sha256]), 'Prerequisite plans'));
      }
      panel.append(details);
      if (plan.status === 'completed' && plan.receipt) {
        const receipt = plan.receipt;
        const metricEntries = Object.entries(receipt.metrics || {})
          .filter(([, value]) => Number.isFinite(value)).slice(0, 6);
        if (metricEntries.length) {
          panel.append(metricsView(metricEntries.map(([key, value]) => [columnLabel(key), value]), false));
        }
        const navActions = node('div');
        navActions.className = 'studio-result-actions';
        if (navigate && asList(receipt.figures).length) {
          navActions.append(button('View figures', () => navigate('figures')));
        }
        if (navigate && asList(receipt.summary_tables).length) {
          navActions.append(button('View findings', () => navigate('findings')));
        }
        if (navActions.children.length) panel.append(navActions);
        const custody = disclosure('Verification & receipt custody');
        const receiptFacts = [
          ['Run ID', receipt.run_id],
          ['Evidence level', evidenceTierLabel(receipt.claim_tier || 'L1_execution_verified')],
        ];
        if (receipt.probability_bounds_status && receipt.probability_bounds_status !== 'not_evaluated') {
          receiptFacts.push(['0 ≤ p ≤ q ≤ 1 check', sentenceCase(receipt.probability_bounds_status)]);
        }
        custody.append(tableView(['Receipt field', 'Verified value'], receiptFacts, 'Run receipt summary'));
        const custodyActions = node('div');
        custodyActions.className = 'studio-result-actions';
        if (digest(receipt.receipt_sha256)) {
          custodyActions.append(digestButton('Receipt SHA-256', receipt.receipt_sha256, {
            receipt_sha256: receipt.receipt_sha256, step_id: plan.operation, delivery_status: 'verified',
          }));
        }
        if (digest(receipt.replay_bundle_sha256)) {
          custodyActions.append(digestButton('Replay bundle SHA-256', receipt.replay_bundle_sha256, {
            artifact_sha256: receipt.replay_bundle_sha256, step_id: 'Replay bundle', delivery_status: 'verified',
          }));
        }
        if (custodyActions.children.length) custody.append(custodyActions);
        const outputEntries = Object.entries(receipt.outputs || {});
        if (outputEntries.length) {
          custody.append(disclosure(`Verified outputs (${outputEntries.length})`, tableView(
            ['Output', 'Kind', 'Format', 'Size', 'Digest'],
            outputEntries.map(([port, ref]) => [
              scientificTermLabel(port),
              scientificTermLabel(ref.kind || ''),
              ref.format ? String(ref.format).toUpperCase() : '—',
              formatBytes(ref.size_bytes),
              digest(ref.sha256)
                ? digestButton('SHA-256', ref.sha256, {
                  artifact_sha256: ref.sha256, step_id: plan.operation, delivery_status: 'verified',
                })
                : '—',
            ]),
            'Verified run outputs',
          )));
        }
        const limits = asList(receipt.limitations);
        if (limits.length) {
          custody.append(disclosure('Limitations', ...limits.map(note => node('p', note))));
        }
        panel.append(custody);
      }
    }
    if (failedPanel) host.append(failedPanel);
    return true;
  }

  function motorCompletedMethod(panel, workflow) {
    const method = workflow.method;
    if (!method) return;
    const percent = new Intl.NumberFormat(undefined, {
      style: 'percent', maximumFractionDigits: 1,
    });
    const sequence = node('ol');
    sequence.className = 'studio-workflow-steps';
    const step = (title, ...details) => {
      const item = node('li');
      item.append(node('strong', title));
      for (const detail of details.filter(Boolean)) item.append(node('p', detail));
      sequence.append(item);
    };
    const settings = workflow.parameters || {};
    const labels = asList(method.population);
    step('Select motor-labeled cells',
      settings.label_column && 'Used supplied annotations from ' + settings.label_column + '.',
      labels.length && 'Included labels: ' + labels.join(' and ') + '.');
    step('Align genes and normalize counts',
      Number.isSafeInteger(method.common_symbols) &&
        `Matched ${cellText(method.common_symbols)} genes across the inputs by exact symbol.`,
      typeof method.normalization === 'string' &&
        `From the ${settings.counts_layer || 'declared counts'} layer, normalized to ${method.normalization}.`);
    const variance = method.pca_explained_variance_fraction;
    const explained = Number.isFinite(variance) ? ' explaining ' + percent.format(variance) + ' of variance' : '';
    const cutoff = Number.isFinite(method.min_fraction_detected)
      ? ' with detection in at least ' + percent.format(method.min_fraction_detected) + ' of mapped cells' : '';
    step('Select features and fit PCA',
      Number.isSafeInteger(workflow.features) &&
        `Used ${cellText(workflow.features)} genes for PCA${cutoff}.`,
      Number.isSafeInteger(method.pca_dimensions) &&
        `Fit one PCA across all stages with ${method.pca_dimensions} components${explained}.`);
    const umap = method.umap;
    if (Number.isInteger(umap?.n_neighbors) && Number.isFinite(umap.min_dist)) {
      const parameters = [`${umap.n_neighbors} neighbors`, `minimum distance ${umap.min_dist}`];
      if (typeof umap.metric === 'string') parameters.push(umap.metric + ' distance');
      if (Number.isInteger(umap.seed)) parameters.push('seed ' + umap.seed);
      step('Build one shared UMAP', parameters.join(' · ') + '.',
        'All stage panels use the same fitted coordinates and axes.');
    }
    const markers = asList(method.marker_genes_held_out);
    if (markers.length)
      step('Profile marker expression', `Summarized ${markers.length} genes separately from the fit by stage and supplied cell state.`);
    panel.append(node('h4', 'Steps run'), sequence);
    const notes = [];
    if (typeof method.hvg_source === 'string') notes.push(node('p', 'Variable genes: ' + method.hvg_source + '.'));
    if (Number.isFinite(method.pca_gene_sd_floor)) notes.push(node('p', 'PCA gene standard-deviation floor: ' + method.pca_gene_sd_floor + '.'));
    if (markers.length) notes.push(node('p', 'Held-out markers: ' + markers.join(', ') + '.'));
    const missing = asList(method.marker_genes_unavailable);
    if (missing.length) notes.push(node('p', 'Unavailable markers: ' + missing.join(', ') + '.'));
    if (notes.length) panel.append(disclosure('Feature and marker settings', ...notes));
    const limits = asList(method.limitations);
    if (limits.length) panel.append(disclosure('Interpretation limits', ...limits.map(note => node('p', note))));
  }

  function figureGallery(panel) {
    let mounted = motorGallery.get(panel);
    if (!mounted) {
      mounted = {abort: new AbortController(), urls: []};
      motorGallery.set(panel, mounted);
    }
    return mounted;
  }

  function verifiedFigure(panel, caption, url, media, options, plotly) {
    const card = section(panel, caption, 'studio-table-card');
    showFigure(panel, card, caption, plotlySource(options, plotly), () => {
      const image = node('img');
      image.className = 'studio-retained-figure';
      image.alt = caption;
      if (!options.artifact) {
        image.src = url;
        card.append(image);
        return;
      }
      const {abort, urls} = figureGallery(panel);
      const status = node('p', 'Loading the verified figure…');
      status.setAttribute('role', 'status');
      card.append(status);
      options.artifact(url, media, abort.signal).then(blob => {
        if (abort.signal.aborted) return;
        image.src = root.URL.createObjectURL(blob);
        urls.push(image.src);
        status.replaceChildren(image);
      }).catch(error => {
        if (!abort.signal.aborted)
          status.textContent = error.message || 'The verified figure is unavailable.';
      });
    });
  }

  function openFullscreenFigure({title, frameSource, pngUrl, options}) {
    const doc = root.document;
    if (!doc?.body) return;
    let dlg = doc.getElementById?.('studio-fullscreen-figure');
    let body;
    if (!dlg) {
      dlg = node('dialog');
      dlg.id = 'studio-fullscreen-figure';
      dlg.className = 'studio-fullscreen-dialog';
      const header = node('div');
      header.className = 'studio-fullscreen-header';
      const heading = node('h3');
      heading.id = 'studio-fullscreen-title';
      const closeBtn = button('Close', () => {
        if (typeof dlg.close === 'function' && dlg.open) dlg.close();
        else dlg.hidden = true;
      });
      header.append(heading, closeBtn);
      body = node('div');
      body.className = 'studio-fullscreen-body';
      dlg.setAttribute('aria-labelledby', 'studio-fullscreen-title');
      dlg.append(header, body);
      dlg.addEventListener?.('click', event => {
        if (event.target === dlg) closeBtn.onclick();
      });
      dlg.addEventListener?.('close', () => body.replaceChildren());
      doc.body.append(dlg);
    } else {
      body = dlg.querySelector?.('.studio-fullscreen-body') || dlg.children?.[1];
      const heading = dlg.querySelector?.('#studio-fullscreen-title');
      if (heading) heading.textContent = title || 'Interactive figure';
    }
    const headingEl = dlg.querySelector?.('#studio-fullscreen-title');
    if (headingEl) headingEl.textContent = title || 'Interactive figure';
    body?.replaceChildren?.();
    if (frameSource) {
      let resolvedSource = frameSource;
      const curTheme = root.document?.documentElement?.dataset?.theme;
      if (curTheme === 'dark' || curTheme === 'light') {
        resolvedSource = frameSource.replace(/([?&]theme=)(?:light|dark)\b/, '$1' + curTheme);
      }
      const frame = node('iframe');
      frame.className = 'studio-fullscreen-frame';
      frame.setAttribute('sandbox', 'allow-scripts');
      frame.setAttribute('referrerpolicy', 'no-referrer');
      frame.title = 'Fullscreen ' + (title || 'figure');
      frame.src = resolvedSource;
      body?.append(frame);
    } else if (pngUrl && body) {
      mountControlPlanePng(dlg, body, title || 'Figure', pngUrl, options);
    }
    dlg.hidden = false;
    if (typeof dlg.showModal === 'function') {
      if (!dlg.open) dlg.showModal();
    } else if (typeof dlg.show === 'function' && !dlg.open) {
      dlg.show();
    }
  }

  function showFigure(panel, card, caption, source, showFallback) {
    if (!source) {
      showFallback();
      return;
    }
    const {signal} = figureGallery(panel).abort;
    const status = node('p', 'Loading the interactive figure…');
    status.setAttribute('role', 'status');
    const frame = node('iframe');
    frame.className = 'studio-plotly-frame';
    frame.dataset.state = 'loading';
    frame.setAttribute('sandbox', 'allow-scripts');
    frame.setAttribute('referrerpolicy', 'no-referrer');
    frame.title = 'Interactive ' + caption;
    const finish = ready => {
      if (timer != null) root.clearTimeout?.(timer);
      root.removeEventListener?.('message', receive);
      status.remove();
      if (ready) frame.dataset.state = 'ready';
      else {
        frame.remove();
        showFallback();
      }
    };
    const receive = event => {
      if (event.source !== frame.contentWindow) return;
      if (event.data?.type === 'studio-plotly-ready') {
        if (Number.isFinite(event.data.height) && event.data.height > 420) {
          frame.style.height = Math.min(960, Math.max(440, Math.ceil(event.data.height) + 28)) + 'px';
        }
        finish(true);
      }
      else if (event.data?.type === 'studio-plotly-error') finish(false);
    };
    const timer = root.setTimeout ? root.setTimeout(() => finish(false), 8000) : null;
    frame.onerror = () => finish(false);
    root.addEventListener?.('message', receive, {signal});
    signal.addEventListener?.('abort', () => {
      if (timer != null) root.clearTimeout?.(timer);
    }, {once: true});
    frame.src = source;
    card.append(status, frame);
  }

  function motorFigure(panel, view, kind, options) {
    const url = motorArtifact(view, kind);
    if (!url || !options.artifact) return;
    const [caption, media] = motorArtifacts[kind];
    const coordinates = kind === 'umap' ? motorArtifact(view, 'coordinates') : null;
    const plotly = coordinates
      ? coordinates.replace('/coordinates/', '/') + '/plotly' : null;
    verifiedFigure(panel, caption, url, media, options, plotly);
  }

  function motorDownloads(panel, view, options, kinds = Object.keys(motorArtifacts)) {
    if (!options.artifact) return;
    const links = node('div');
    links.className = 'studio-result-actions';
    for (const kind of kinds) {
      const [caption, media, filename] = motorArtifacts[kind];
      const url = motorArtifact(view, kind);
      if (!url) continue;
      links.append(button('Download ' + caption, async () => {
        try {
          const blob = await options.artifact(url, media);
          const objectURL = root.URL.createObjectURL(blob);
          const link = node('a');
          link.href = objectURL;
          link.download = filename;
          link.click();
          root.setTimeout(() => root.URL.revokeObjectURL(objectURL), 1000);
        } catch (error) {
          options.message?.(error.message || 'The requested artifact is unavailable.', true);
        }
      }));
    }
    if (links.children.length) panel.append(disclosure('Downloads', links));
  }

  function localAnalysis(host, tab, view, options) {
    const report = view.local_analysis;
    if (!report) return;
    if (tab === 'figures') {
      for (const item of asList(report.figures)) {
        if (!digest(item.sha256)) continue;
        const url = '/api/scientific/adaptive/' + view.session_id + '/local-analysis/' + item.sha256 + '.png';
        verifiedFigure(host, item.title, url, 'image/png', options);
      }
      return;
    }
    const panel = section(host, report.title);
    panel.append(node('p', report.summary),
      node('p', 'Local analysis of this investigation’s inputs. The shared UMAP has a separate DevHarness receipt.'));
    for (const item of asList(report.findings)) {
      panel.append(node('h4', item.title), node('p', item.text));
    }
    if (tab === 'findings') {
      for (const item of asList(report.tables)) {
        panel.append(node('h4', item.caption), tableView(item.columns, item.rows, item.caption));
      }
    }
    if (tab === 'overview') {
      const actions = node('div');
      actions.className = 'studio-result-actions';
      actions.append(button('View developmental findings', () => options.navigate?.('findings')),
        button('View analysis figures', () => options.navigate?.('figures')));
      panel.append(actions);
    }
  }

  function motorUmapSession(host, tab, view, options) {
    const workflow = view.shared_motor_umap;
    if (workflow.status !== 'completed') {
      const panel = section(host, 'Shared motor-neuron UMAP');
      panel.append(pill(workflow.status, workflowStatus[workflow.status] || 'Unavailable'));
      if (workflow.error) panel.append(node('p', workflow.error));
      panel.append(button('Open Workflows', () => options.navigate?.('workflows')));
      return;
    }
    if (tab === 'figures') {
      for (const kind of ['umap', 'markers']) motorFigure(host, view, kind, options);
      motorDownloads(host, view, options);
      return;
    }
    const title = 'Motor-neuron composition by stage';
    const panel = section(host, tab === 'overview' ? 'Shared motor-neuron UMAP' : title);
    const rows = asList(workflow.stages);
    const percent = new Intl.NumberFormat(undefined, {style: 'percent', maximumFractionDigits: 1});
    if (tab === 'overview') {
      appendMotorOverview(panel, workflow, rows, percent, options);
      return;
    }
    const first = rows[0], last = rows.at(-1);
    if (rows.length > 1 && [first, last].every(row => Number.isFinite(row.neuron_share_of_motor))) {
      const rate = row => `${percent.format(row.neuron_share_of_motor)} at ${row.stage}`;
      panel.append(node('p', `Of the motor-labeled cells, neurons account for ${rate(first)} and ${rate(last)}.`));
    }
    if (rows.length) panel.append(tableView(
      ['Stage', 'All cells', 'Motor-labeled cells', 'Motor share of all cells',
        'Motor neuroblasts', 'Motor neurons', 'Neuron share of motor-labeled cells'],
      rows.map(row => [row.stage, row.all_cells, row.motor_cells,
        Number.isFinite(row.motor_share_of_all) ? percent.format(row.motor_share_of_all) : '—',
        row.neuroblast, row.neuron,
        Number.isFinite(row.neuron_share_of_motor) ? percent.format(row.neuron_share_of_motor) : '—']), title,
    ));
    appendMotorStageChanges(panel, rows);
    const limits = asList(workflow.method?.limitations);
    const interpretation = limits.length ? limits : asList(workflow.limitations);
    panel.append(disclosure('Interpretation', ...(interpretation.length ?
      interpretation : motorLimits).map(note => node('p', note))));
  }

  function appendMotorOverview(panel, workflow, rows, percent, options) {
    panel.append(node('h4', 'Run summary'));
    if (Number.isSafeInteger(workflow.cells) && rows.length) {
      const stages = new Intl.ListFormat().format(rows.map(row => row.stage));
      panel.append(node('p', `Mapped ${cellText(workflow.cells)} cells with motor-neuron or motor-neuroblast annotations across ${stages} on one shared UMAP.`));
    }
    const rates = rows.filter(row => Number.isFinite(row.neuron_share_of_motor) &&
      row.neuron_share_of_motor >= 0 && row.neuron_share_of_motor <= 1);
    if (rates.length > 1) {
      const [first, last] = [rates[0], rates.at(-1)];
      const change = (last.neuron_share_of_motor - first.neuron_share_of_motor) * 100;
      const changeText = change === 0 ? '' :
        ` The change from ${first.stage} to ${last.stage} was ${change > 0 ? '+' : '−'}${cellText(Number(Math.abs(change).toFixed(1)))} percentage points.`;
      const shares = new Intl.ListFormat().format(rates.map(row =>
        percent.format(row.neuron_share_of_motor) + ' at ' + row.stage));
      panel.append(node('h4', 'Key finding'),
        node('p', 'Among motor-labeled cells, the neuron-labeled share was ' + shares + '.' + changeText));
    }
    if (rates.length) {
      const figure = node('figure');
      figure.className = 'studio-motor-composition';
      const stages = node('ul');
      for (const row of rates) {
        const item = node('li');
        const meter = node('meter');
        meter.min = 0;
        meter.max = 1;
        meter.value = row.neuron_share_of_motor;
        const share = percent.format(meter.value);
        meter.setAttribute('aria-label', `Neuron share at ${row.stage}`);
        meter.setAttribute('aria-valuetext', share);
        const counts = Number.isSafeInteger(row.neuron) && Number.isSafeInteger(row.motor_cells)
          ? `${cellText(row.neuron)} of ${cellText(row.motor_cells)}` : '';
        const readout = node('span');
        readout.append(node('strong', share), node('small', counts));
        item.append(node('strong', row.stage), meter, readout);
        stages.append(item);
      }
      figure.append(node('figcaption', 'Neuron-labeled cells by stage'), stages);
      panel.append(figure);
    }
    const method = workflow.method;
    if (Number.isSafeInteger(workflow.features) && Number.isSafeInteger(method?.pca_dimensions)) {
      panel.append(node('h4', 'How to read the UMAP'),
        node('p', `The shared embedding used ${cellText(workflow.features)} genes and ${cellText(method.pca_dimensions)} PCA components. The stage panels show different subsets of that same embedding.`));
    }
    const recorded = asList(method?.limitations);
    const limits = recorded.length ? recorded : asList(workflow.limitations);
    if (limits.length) {
      const notes = node('ul');
      for (const limit of limits) notes.append(node('li', limit));
      notes.className = 'studio-motor-limits';
      panel.append(node('h4', 'Interpretation limits'), notes);
    }
    const actions = node('div');
    actions.className = 'studio-result-actions';
    actions.append(button('View findings', () => options.navigate?.('findings')),
      button('View workflow', () => options.navigate?.('workflows')),
      button('View figures', () => options.navigate?.('figures')));
    panel.append(actions);
  }

  function appendMotorStageChanges(panel, rows) {
    const comparisons = [];
    const signed = new Intl.NumberFormat(undefined, {
      signDisplay: 'exceptZero', maximumFractionDigits: 1,
    });
    for (let i = 1; i < rows.length; i++) {
      const [start, end] = [rows[i - 1], rows[i]];
      if (![start, end].every(row =>
        [row.neuroblast, row.neuron, row.neuron_share_of_motor].every(Number.isFinite))) continue;
      comparisons.push([
        `${start.stage} → ${end.stage}`,
        signed.format(end.neuroblast - start.neuroblast),
        signed.format(end.neuron - start.neuron),
        signed.format((end.neuron_share_of_motor - start.neuron_share_of_motor) * 100) + ' pp',
      ]);
    }
    if (comparisons.length) panel.append(node('h4', 'Changes between stages'),
      tableView(['Comparison', 'Motor neuroblasts', 'Motor neurons', 'Neuron share change'],
        comparisons, 'Changes between stages'),
      node('p', 'Differences use captured-cell counts. pp means percentage points.'));
  }

  function runTables(runs) {
    return runs.flatMap(run => asList(run.summary_tables)
      .map((table, index) => ({table, run, index})).filter(({table}) => verifiedTable(table)));
  }

  function sessionData(view, options) {
    const plugin = view.plugin_session || {};
    const runs = [...asList(plugin.runs), ...privatePlans(view).filter(plan =>
      plan.status !== 'completed' || verifiedPrivateRun(plan))];
    const steps = asList(view.graph?.entries).filter(row => row.entry_kind === 'step');
    const attempts = asList(view.graph?.entries).filter(row => row.entry_kind === 'attempt');
    const failures = ['failed', 'interrupted', 'cancelled', 'rejected'];
    const failedRunIds = new Set(
      runs.filter(row => failures.includes(row.status) && row.run_id).map(row => row.run_id),
    );
    const stepFailures = view.control_plane_session === true
      ? steps.filter(row => failures.includes(row.status) && !failedRunIds.has(row.run_id))
      : steps.filter(row => failures.includes(row.status));
    const diagnostics = [
      ...attempts.filter(row => failures.includes(row.status)),
      ...stepFailures,
      ...runs.filter(row => failures.includes(row.status)),
    ];
    const failureRows = diagnostics.map(row => [row.step_id || humanize(row.operation),
      humanize(row.status),
      row.failure_diagnostics?.summary || humanize(row.reason || row.warnings?.[0]),
      row.generation ?? row.run_id]);
    const completed = runs.filter(run => run.status === 'completed');
    const local = asList(options.localTables).filter(verifiedTable);
    const aims = asList(options.thesis?.aims).length
      ? asList(options.thesis?.aims) : asList(view.control_plane?.aims);
    return {plugin, runs, completed, steps, failureRows, sessionId: view.session_id,
      pluginLinked: view.plugin_linked === true,
      controlPlane: view.control_plane_session === true,
      controlPlaneData: view.control_plane || null,
      packages: asList(view.packages), aims,
      tables: [...runTables(completed),
        ...local.map(table => ({table}))]};
  }

  function completedSteps(data) {
    return data.pluginLinked ? data.steps.filter(step =>
      ['succeeded', 'completed'].includes(step.status)) : [];
  }

  function pluginRunReport(host, data, options, animate) {
    const run = data.completed[0];
    const steps = completedSteps(data);
    if (!run && !steps.length) return false;
    const report = section(host, 'Run summary');
    if (run) {
      const admitted = asList(data.controlPlaneData?.inputs).map(item => item.name).filter(Boolean);
      const plan = asList(data.plugin.plans).find(item => item.plan_id === run.plan_id);
      const files = admitted.length ? admitted
        : asList(plan?.inputs).map(input => input.name).filter(Boolean);
      const subjects = files.length ? files : [data.plugin.dataset_label].filter(Boolean);
      const opTitle = operationLabel(run.operation);
      report.append(node('p', `${opTitle} completed (${data.completed.length} verified ${data.completed.length === 1 ? 'run' : 'runs'}` +
        (subjects.length && subjects.length <= 4 ? ' on ' + new Intl.ListFormat().format(subjects) : '') + ').'));
      const metrics = Object.entries(run.metrics || {}).filter(([, value]) => Number.isFinite(value));
      if (metrics.length) report.append(metricsView(metrics.slice(0, 5)
        .map(([key, value]) => [sentenceCase(key), value]), animate));
      const seenCaptions = new Set();
      const tables = data.completed.flatMap(item => asList(item.summary_tables).filter(verifiedTable))
        .filter(table => {
          if (seenCaptions.has(table.caption)) return false;
          seenCaptions.add(table.caption);
          return true;
        });
      if (tables.length) {
        const list = node('ul');
        for (const table of tables) {
          const item = node('li', table.caption);
          if (table.rows.length === 1 && table.columns.length === 2) {
            const [label, value] = table.rows[0];
            item.append(node('span', ' · ' + cellText(label) + ' ' + cellText(value)));
          }
          list.append(item);
        }
        report.append(node('h4', 'Available results'), list);
      }
      if (asList(run.warnings).includes('verified_receipt_unavailable')) {
        report.append(node('p', 'The run completed. Its verified receipt is unavailable.'));
      }
      const limits = asList(run.limitations);
      if (limits.length) report.append(node('p', limits[0]));
    } else {
      report.append(node('p', 'Completed steps: ' + steps.map(step => humanize(step.step_id)).join(' · ') + '.'));
    }
    const actions = node('div');
    actions.className = 'studio-result-actions';
    actions.append(button('View findings', () => options.navigate?.('findings')),
      button('View workflow', () => options.navigate?.('workflows')));
    report.append(actions);
    return true;
  }

  function pluginWorkflow(host, view) {
    if (view?.plugin_linked !== true) return false;
    const data = sessionData(view, {});
    const steps = completedSteps(data);
    const comparison = view.retained_comparison;
    if (!data.completed.length && !steps.length && !comparison) return false;
    const record = section(host, 'Workflow record');
    for (const run of data.completed) {
      const operation = humanize(run.operation) || 'Analysis';
      const details = disclosure(operation.charAt(0).toUpperCase() + operation.slice(1) +
        (run.run_id ? ' · ' + run.run_id.slice(0, 8) : ''));
      details.open = data.completed[0] === run;
      const plan = asList(data.plugin.plans).find(item => item.plan_id === run.plan_id);
      const inputs = asList(plan?.inputs);
      if (inputs.length) details.append(tableView(['Input', 'Role', 'Format'],
        inputs.map(item => [item.name, humanize(item.role), item.file_type]), 'Run inputs'));
      if (plan?.design_summary && Object.keys(plan.design_summary).length)
        details.append(disclosure('Recorded settings', node('pre', JSON.stringify(plan.design_summary, null, 2))));
      const receipts = asList(run.tool_receipts);
      if (receipts.length) {
        details.append(node('h4', 'Recorded steps'));
        const list = node('ol');
        for (const receipt of receipts) {
          const name = receipt.step || receipt.operation || 'Tool execution';
          const item = node('li', name);
          if (digest(receipt.receipt_sha256)) item.append(digestButton(
            'Inspect receipt', receipt.receipt_sha256, {receipt_sha256: receipt.receipt_sha256, step_id: name},
          ));
          list.append(item);
        }
        details.append(list);
      } else if (asList(run.warnings).includes('verified_receipt_unavailable')) {
        details.append(node('p', 'The verified execution record is unavailable.'));
      }
      const results = asList(run.summary_tables).filter(verifiedTable);
      if (results.length) details.append(node('p', 'Outputs: ' + results.map(table => table.caption).join(' · ') + '.'));
      record.append(details);
    }
    if (steps.length) record.append(tableView(['Step', 'Status'], steps.map(step =>
      [humanize(step.step_id), humanize(step.status)]), 'Completed workflow steps'));
    if (comparison) {
      const stages = asList(comparison.stages);
      if (stages.length) record.append(tableView(['Stage', 'Dataset', 'Cells'], stages.map(stage =>
        [stage.label, stage.dataset, stage.cells]), 'Comparison inputs'));
      const figures = retainedFigures(view);
      if (figures.length) record.append(node('p', 'Retained plots: ' + figures.map(figure => figure.title).join(' · ') + '.'));
    }
    return true;
  }

  function parseInventoryLines(idLines) {
    const parsedRows = [];
    const rawFallback = [];
    const sizeBySha = new Map();
    const re = /^-\s+(Observed|Declared|Inferred|Unknowns)\.\s+(\S+)\s+((?:a-|out-)?([0-9a-f]{32,64}))\s+in\s+(\S+)\s+format,\s+(\d+)\s+bytes\b(.*)$/i;
    for (const line of idLines) {
      const m = re.exec(unescapeMarkdown(line).trim());
      if (m) {
        const [, kind, role, id, hexDigest, fmt, sizeStr] = m;
        const size = Number(sizeStr);
        if (hexDigest && Number.isFinite(size)) sizeBySha.set(hexDigest.toLowerCase(), size);
        parsedRows.push([
          sentenceCase(kind),
          scientificTermLabel(role),
          fmt.toUpperCase(),
          Number.isFinite(size) ? formatBytes(size) : sizeStr,
          id,
        ]);
      } else rawFallback.push(line);
    }
    return {parsedRows, rawFallback, sizeBySha};
  }

  function normalizeAimOutcomes(pkg, data) {
    const pkgOutcomes = asList(pkg?.aim_outcomes).filter(a => a && typeof a === 'object');
    if (pkgOutcomes.length) return pkgOutcomes;
    return asList(data?.aims)
      .filter(a => a && typeof a === 'object' && a.outcome && typeof a.outcome === 'object')
      .map(a => ({
        aim_id: a.aim_id,
        question: a.question,
        estimand: a.estimand,
        status: a.outcome.status || a.status,
        epistemic_state: a.epistemic_state,
        claim_tier: a.claim_tier,
        rationale: a.outcome.rationale,
        uncertainty: a.outcome.uncertainty,
        competing_explanations: asList(a.competing_explanations),
      }));
  }

  function reportSummary(host, pkg, data, options) {
    const entries = asList(pkg?.report_sections);
    if (!pkg?.summary_md && !pkg?.report_status_note && !entries.length) return false;
    const panel = section(host, 'Research summary');
    if (pkg.report_status_note) panel.append(node('p', pkg.report_status_note));
    const figureCount = entries.reduce((sum, entry) => sum + asList(entry?.figures).length, 0);
    const refCount = asList(pkg.references).filter(ref => citationUrl(ref)).length;
    const aimOutcomes = normalizeAimOutcomes(pkg, data);
    const topTier = (pkg.claim_tier && pkg.claim_tier !== 'none' ? pkg.claim_tier : null)
      || aimOutcomes.map(a => a.claim_tier).find(Boolean)
      || asList(data.aims).map(a => a.claim_tier).find(Boolean)
      || asList(data.completed).map(r => r.claim_tier).find(Boolean) || 'L1_execution_verified';
    const cpInputs = asList(data.controlPlaneData?.inputs);
    const inputCount = cpInputs.length;
    const kpiTiles = [
      ['Outcome', sentenceCase(pkg.outcome || data.controlPlaneData?.epistemic_state || 'completed')],
      ['Evidence level', evidenceTierLabel(topTier)],
      inputCount ? ['Datasets', cellText(inputCount)] : null,
      data.completed.length ? ['Completed analyses', cellText(data.completed.length)] : null,
      figureCount ? ['Figures', cellText(figureCount)] : null,
      refCount ? ['Verified citations', cellText(refCount)] : null,
    ].filter(Boolean);
    if (kpiTiles.length >= 2) {
      const strip = node('div');
      strip.className = 'studio-kpi-strip';
      for (const [k, v] of kpiTiles) {
        const tile = node('div');
        tile.className = 'studio-kpi-tile';
        if (k === 'Evidence level') tile.title = evidenceTierScope(topTier);
        tile.append(node('span', k), node('strong', v));
        strip.append(tile);
      }
      panel.append(strip);
    }

    const legacyNote = 'The literature audit records citation custody. Semantic entailment remains unverified.';
    const lines = (pkg.summary_md || '').slice(0, 65536).split(/\r?\n/)
      .filter(line => !Array.isArray(pkg.references) || line !== legacyNote);
    const referencesAt = asList(pkg.references).length || pkg.report_status_note
      ? lines.lastIndexOf('## References') : -1;
    if (referencesAt >= 0) lines.splice(referencesAt);

    const hasSec = h => lines.some(line => line.trim() === h);
    const hasFindingsSec = entries.length > 0 || hasSec('## What happened?');
    const navBar = node('nav');
    navBar.className = 'studio-report-nav';
    navBar.setAttribute('aria-label', 'Report sections');
    const navLinks = node('div');
    navLinks.className = 'studio-report-nav-links';
    const navSpec = [
      hasSec('## What data do I have?') || inputCount ? ['studio-sec-data', 'Data & Design'] : null,
      hasSec('## Which methods are appropriate, and why?') ? ['studio-sec-methods', 'Methods'] : null,
      hasFindingsSec ? ['studio-sec-findings', 'Findings & Figures'] : null,
      hasSec('## What can I conclude, and what remains uncertain?') || aimOutcomes.length ? ['studio-sec-conclusions', 'Conclusions & Uncertainty'] : null,
      refCount ? ['studio-sec-references', 'References'] : null,
    ].filter(Boolean);
    for (const [targetId, labelText] of navSpec) {
      const jump = button(labelText, () => {
        const elTarget = root.document?.getElementById?.(targetId) || host.querySelector?.('#' + targetId);
        elTarget?.scrollIntoView?.({behavior: 'smooth', block: 'start'});
      });
      navLinks.append(jump);
    }
    const printBtn = button('Print / Save PDF', () => root.print?.());
    printBtn.className += ' studio-report-print';
    navBar.append(navLinks, printBtn);
    panel.append(navBar);

    let cursor = 0;
    const isArtifactIdLine = line =>
      /^-\s+(?:Observed|Declared|Inferred|Unknowns)\.\s+.*\b(?:a-|out-)?[0-9a-f]{32,64}\b/i.test(line);
    const isOperationalSlopLine = line => {
      const s = unescapeMarkdown(String(line || '').trim());
      return /^-\s+plugin-[a-f0-9]{32}\s+recorded\s+(?:failed|cancelled|interrupted|aborted)\b/i.test(s)
        || /^(?:-\s+)?The run produced no accepted scientific output\.?$/i.test(s)
        || /^(?:-\s+)?Python script exited with code \d+:/i.test(s)
        || /^(?:-\s+)?Inspect failure_diagnostics\.stderr_tail/i.test(s)
        || /^(?:-\s+)?Exploratory script outputs carry execution evidence only\.?$/i.test(s)
        || /^Clinical release is held\.?$/i.test(s);
    };
    const normPara = text => text.replace(/^[-*]\s+/, '').replace(/\s+/g, ' ').trim().toLowerCase();
    const conclusionRationales = new Set(
      hasSec('## What can I conclude, and what remains uncertain?')
        ? aimOutcomes.map(a => normPara(String(a.rationale || ''))).filter(s => s.length > 20)
        : [],
    );
    const seenParagraphs = new Set();
    let lastQuestion = '';
    const cleanNarrativeLines = blockLines => {
      const out = [];
      let sectionHeading = '';
      for (let idx = 0; idx < blockLines.length; idx++) {
        const raw = blockLines[idx];
        const trimmed = raw.trim();
        if (trimmed === '# RNA-seq thesis research package') continue;
        if (/^##\s+/.test(trimmed)) {
          sectionHeading = trimmed;
          out.push(raw);
          continue;
        }
        if (isOperationalSlopLine(raw)) continue;
        if (sectionHeading === '## What question am I investigating?') {
          if (trimmed && !trimmed.startsWith('-')) lastQuestion = trimmed;
          const aimLine = /^-\s+[a-z0-9_-]+\.\s+(.+)$/i.exec(trimmed);
          if (aimLine) {
            const aimText = aimLine[1].trim();
            if (lastQuestion && aimText === lastQuestion) continue;
            out.push(aimText);
            continue;
          }
        }
        if (sectionHeading === '## Which methods are appropriate, and why?' &&
            trimmed === 'The [versioned methods](methods.md) describe the recorded procedures.') {
          const nextNonEmpty = blockLines.slice(idx + 1).find(line => line.trim());
          if (nextNonEmpty && !/^##\s+/.test(nextNonEmpty.trim())) {
            continue;
          }
          const methodObjectives = asList(data.controlPlaneData?.plans)
            .filter(p => p.status === 'completed' && typeof p.objective === 'string' && p.objective.trim())
            .map(p => '- ' + p.objective.trim());
          if (methodObjectives.length) {
            out.push(...methodObjectives);
            continue;
          }
          out.push('Recorded analysis procedures are listed under Code and Evidence.');
          continue;
        }
        if (sectionHeading === '## What happened?' && /^-\s+Aim\s+[a-z0-9_-]+\s+recorded\s+[a-z0-9_\\-]+\.?$/i.test(trimmed)) {
          continue;
        }
        if (sectionHeading === '## What happened?' && trimmed && conclusionRationales.has(normPara(trimmed))) {
          continue;
        }
        const conclMatch = /^The investigation recorded ([^.]+)\.\s*Its highest supported evidence tier is ([A-Za-z0-9_\\]+)\.?$/.exec(trimmed);
        if (conclMatch) {
          const outcomeText = sentenceCase(unescapeMarkdown(conclMatch[1]));
          const tierText = evidenceTierLabel(unescapeMarkdown(conclMatch[2]));
          out.push(`Outcome: ${outcomeText} — Evidence level: ${tierText}.`);
          continue;
        }
        if (trimmed && !/^\|/.test(trimmed) && !/^#/.test(trimmed) && !/^\d+\./.test(trimmed) && !/^```/.test(trimmed)) {
          const key = normPara(trimmed);
          if (key.length > 40 && seenParagraphs.has(key)) continue;
          seenParagraphs.add(key);
        }
        out.push(raw);
      }
      return out;
    };

    const appendSectionAnchor = (id, parent) => {
      if (!id) return;
      const anchor = node('div');
      anchor.id = id;
      anchor.className = 'studio-section-anchor';
      parent.append(anchor);
    };

    const renderDataSection = (sectionLines) => {
      const wrap = node('div');
      wrap.id = 'studio-sec-data';
      wrap.className = 'studio-section-anchor';
      const idLines = sectionLines.slice(1).filter(isArtifactIdLine);
      const parsed = parseInventoryLines(idLines);
      const proseLines = sectionLines.slice(1).filter(line => !isArtifactIdLine(line));
      wrap.append(markdown(sectionLines[0]));
      if (cpInputs.length) {
        const inputRows = cpInputs.map(item => {
          const sha = String(item.sha256 || '').toLowerCase();
          const size = Number.isFinite(item.size_bytes) ? item.size_bytes : parsed.sizeBySha.get(sha);
          return [
            item.name || item.artifact_id || 'Dataset',
            item.format ? String(item.format).toUpperCase() : '—',
            Number.isSafeInteger(item.observations) ? item.observations : '—',
            Number.isSafeInteger(item.features) ? item.features : '—',
            scientificTermLabel(item.representation_class || item.kind || 'Observed input'),
            Number.isFinite(size) ? formatBytes(size) : '—',
          ];
        });
        wrap.append(tableView(
          ['Dataset', 'Format', 'Cells / Observations', 'Features', 'Representation', 'Size'],
          inputRows,
          'Data & experimental design',
        ));
      }
      const estimand = aimOutcomes.map(a => a.estimand).find(Boolean)
        || asList(data.aims).map(a => a.estimand).find(Boolean);
      if (typeof estimand === 'string' && estimand.trim()) {
        const designNote = node('p', 'Design & estimand: ' + estimand.trim());
        designNote.className = 'studio-design-note';
        wrap.append(designNote);
      }
      if (proseLines.some(line => line.trim())) {
        wrap.append(markdown(proseLines.join('\n')));
      }
      if (!cpInputs.length && idLines.length) {
        const note = node('p', 'Input provenance digests are available in the Evidence tab.');
        note.className = 'field-note';
        wrap.append(note);
        if (options?.navigate) {
          const actions = node('div');
          actions.className = 'studio-result-actions';
          actions.append(button('Inspect in Evidence', () => options.navigate('evidence')));
          wrap.append(actions);
        }
      }
      panel.append(wrap);
    };

    const renderConclusionsSection = (sectionLines) => {
      const wrap = node('div');
      wrap.id = 'studio-sec-conclusions';
      wrap.className = 'studio-section-anchor';
      wrap.append(markdown(sectionLines[0]));
      const bodyLines = sectionLines.slice(1).filter(line => line.trim());
      const outcomeLine = bodyLines.find(line => line.trim().startsWith('Outcome:'));
      const extraBullets = bodyLines
        .filter(line => line !== outcomeLine)
        .map(line => unescapeMarkdown(line.trim().replace(/^[-*]\s+/, '')))
        .filter(text => Boolean(text) && !isOperationalSlopLine(text));

      const rationales = Array.from(new Set(
        aimOutcomes.map(a => String(a.rationale || '').trim()).filter(Boolean),
      ));
      const uncertainties = Array.from(new Set([
        ...aimOutcomes.map(a => String(a.uncertainty || '').trim()).filter(Boolean),
        ...extraBullets,
      ]));
      const alternatives = aimOutcomes.flatMap(a => asList(a.competing_explanations))
        .filter(c => c && typeof c === 'object' && (c.explanation || c.discriminating_check));

      const card = node('div');
      card.className = 'studio-conclusions-card';
      if (outcomeLine) card.append(node('p', outcomeLine));
      if (rationales.length) {
        card.append(node('h4', 'Key biological conclusions'));
        if (rationales.length === 1) card.append(node('p', rationales[0]));
        else {
          const ul = node('ul');
          rationales.forEach(text => ul.append(node('li', text)));
          card.append(ul);
        }
      } else if (bodyLines.length && !outcomeLine) {
        card.append(markdown(bodyLines.join('\n')));
      }
      if (uncertainties.length) {
        card.append(node('h4', 'Recorded uncertainties & study limits'));
        const ul = node('ul');
        uncertainties.forEach(text => ul.append(node('li', text)));
        card.append(ul);
      }
      const scope = node('p', evidenceTierScope(topTier));
      scope.className = 'studio-conclusions-scope';
      card.append(scope, evidenceTierLadder(topTier));
      if (alternatives.length) {
        card.append(node('h4', 'Alternative explanations evaluated'));
        card.append(tableView(
          ['Alternative explanation', 'Discriminating check'],
          alternatives.map(c => [c.explanation || c.explanation_id || '—', c.discriminating_check || '—']),
          'Alternative explanations evaluated',
        ));
      }
      wrap.append(card);
      panel.append(wrap);
    };

    const renderNarrativeBlock = text => {
      const blockLines = cleanNarrativeLines(text.split('\n'));
      const chunks = [];
      let current = [];
      for (const line of blockLines) {
        if (/^##\s+/.test(line.trim()) && current.length) {
          chunks.push(current);
          current = [];
        }
        current.push(line);
      }
      if (current.length) chunks.push(current);
      for (const chunk of chunks) {
        const heading = chunk[0]?.trim() || '';
        if (heading === '## What data do I have?') {
          renderDataSection(chunk);
        } else if (heading === '## Which methods are appropriate, and why?') {
          appendSectionAnchor('studio-sec-methods', panel);
          panel.append(markdown(chunk.join('\n')));
        } else if (heading === '## What happened?') {
          appendSectionAnchor('studio-sec-findings', panel);
          if (chunk.some(l => l.trim())) panel.append(markdown(chunk.join('\n')));
        } else if (heading === '## What can I conclude, and what remains uncertain?') {
          renderConclusionsSection(chunk);
        } else if (chunk.some(l => l.trim())) {
          panel.append(markdown(chunk.join('\n')));
        }
      }
    };
    const narrativeThrough = end => {
      const text = lines.slice(cursor, end).join('\n');
      if (text.trim()) renderNarrativeBlock(text);
      cursor = end;
    };
    const isFacetedSidecar = tbl => {
      const cols = asList(tbl?.columns);
      const rows = asList(tbl?.rows);
      if (!cols.length || !/^(?:facet|panel)$/i.test(String(cols[0] || ''))) return false;
      return new Set(rows.map(r => (Array.isArray(r) ? r[0] : null)).filter(v => v != null)).size > 1;
    };
    for (const entry of entries) {
      const figures = asList(entry?.figures);
      if (!figures.length || typeof entry.title !== 'string' || !entry.title) continue;
      // The sealed Markdown escapes the section title and lists its exact file pairs in order.
      const title = entry.title.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
        .replace(/[\\`*_{}[\]()#+|~]/g, '\\$&');
      const heading = lines.indexOf('### ' + title, cursor);
      narrativeThrough(heading < 0 ? lines.length : heading);
      if (heading >= 0) {
        cursor++;
        if (lines[cursor] === '') cursor++;
      }
      const figureMeta = figures.map((ref, index) => {
        const bound = /^[a-f0-9]{32}$/.test(ref.run_id) && digest(ref.image_sha256) && digest(ref.data_sha256);
        const marker = `- [Verified figure](${ref.image}) and [numeric sidecar](${ref.numeric_sidecar}). `;
        const rawAssessment = bound && heading >= 0 && lines[cursor]?.startsWith(marker + 'Scientific assessment is ')
          ? lines[cursor++].slice(marker.length) : '';
        const parsedAssessment = rawAssessment ? unescapeMarkdown(rawAssessment) : '';
        const assessment = /^Scientific assessment is (?:unavailable|pending)\.?$/i.test(parsedAssessment.trim())
          ? '' : parsedAssessment;
        const run = data.completed.find(item => item.run_id === ref.run_id);
        const match = bound && asList(run?.figures).find(item => item.sha256 === ref.image_sha256 &&
          item.sidecar_sha256 === ref.data_sha256);
        const sidecarTable = verifiedTable(ref.table) ? ref.table
          : verifiedTable(match?.table) ? match.table : null;
        return {ref, index, bound, assessment, run, match, sidecarTable};
      });
      const anyFaceted = figureMeta.some(item => isFacetedSidecar(item.sidecarTable));
      const grid = node('div');
      grid.className = figures.length === 2 && !anyFaceted ? 'studio-report-figures paired' : 'studio-report-figures';
      panel.append(node('h5', entry.title), grid);
      for (const {ref, index, bound, assessment, run, match, sidecarTable} of figureMeta) {
        const figTitle = ref.title || match?.title || `Figure ${index + 1}`;
        const figure = node('figure'), plot = node('div'), footer = node('div');
        plot.className = 'studio-plot-stage';
        footer.className = 'studio-figure-footer';
        const footerTop = node('div');
        footerTop.className = 'studio-figure-footer-top';
        footerTop.append(node('figcaption', [figTitle, assessment].filter(Boolean).join(' · ')));
        const figActions = node('div');
        figActions.className = 'studio-result-actions';
        const path = `/api/scientific/adaptive/${data.sessionId}/package/${pkg.root_sha256}/figure/${ref.image_sha256}/${ref.data_sha256}.png`;
        const sealed = bound && /^[a-f0-9]{32}$/.test(data.sessionId) && digest(pkg.root_sha256) &&
          ref.download_path === path;
        const png = sealed ? path : controlPlaneFigurePath(data, run, match);
        const expectedPkgPlotly = `/api/scientific/adaptive/${data.sessionId}/package/${pkg.root_sha256}/figure/${ref.image_sha256}/${ref.data_sha256}/plotly`;
        const pkgPlotly = bound && /^[a-f0-9]{32}$/.test(data.sessionId) && digest(pkg.root_sha256) &&
          ref.plotly_path === expectedPkgPlotly ? expectedPkgPlotly : null;
        const matchPlotly = match && controlPlanePlotlyPath(data, run, match.plotly_path);
        const frameSource = plotlySource(options, pkgPlotly || matchPlotly);
        if (png || frameSource) {
          figActions.append(button('Expand', () => openFullscreenFigure({
            title: figTitle, frameSource, pngUrl: png, options,
          })));
        }
        if (png) {
          figActions.append(button('Download PNG', async () => {
            const filename = (figTitle.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'figure') + '.png';
            if (!options?.artifact) {
              const link = node('a');
              link.href = png;
              link.download = filename;
              link.click();
              return;
            }
            try { downloadStudioBlob(await options.artifact(png, 'image/png'), filename); }
            catch (error) { options.message?.(error.message || 'Figure download unavailable.', true); }
          }));
        }
        if (figActions.children.length) footerTop.append(figActions);
        footer.append(footerTop);
        if (sidecarTable) {
          footer.append(disclosure('Data table',
            interactiveTableView(sidecarTable.columns, sidecarTable.rows, figTitle, {totalRows: sidecarTable.total_rows})));
        }
        figure.append(plot, footer);
        grid.append(figure);

        const showPngFallback = () => {
          if (png) mountControlPlanePng(host, plot, figTitle, png, options);
          else plot.replaceChildren(node('p', 'Figure preview unavailable.'));
        };
        showFigure(host, plot, figTitle, frameSource, showPngFallback);
      }
    }
    narrativeThrough(lines.length);
    return true;
  }

  const citationDoi = /^10\.\d{4,9}\/[-._;()/:a-z0-9]+$/i;
  const citationPmid = /^[1-9]\d{0,9}$/;
  const safeDoi = value => typeof value === 'string' && citationDoi.test(value) &&
    !value.split('/').some(part => !part || part === '.' || part === '..');
  function citationUrl(ref) {
    if (typeof ref?.url !== 'string' || /\s/.test(ref.url)) return null;
    try {
      const url = new URL(ref.url);
      if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) return null;
      if (url.host === 'doi.org' && safeDoi(ref.doi) &&
          decodeURIComponent(url.pathname.slice(1)) === ref.doi) return url.href;
      if (url.host === 'pubmed.ncbi.nlm.nih.gov' && typeof ref.pmid === 'string' &&
          citationPmid.test(ref.pmid) && url.pathname === '/' + ref.pmid + '/')
        return url.href;
    } catch (_) { /* A malformed identifier has no outgoing link. */ }
    return null;
  }

  function reportReferences(host, pkg) {
    const list = node('ol');
    list.className = 'studio-report-references';
    for (const ref of asList(pkg?.references)) {
      const href = citationUrl(ref);
      if (!href) continue;
      const identifiers = [safeDoi(ref.doi) && `DOI ${ref.doi}`,
        typeof ref.pmid === 'string' && citationPmid.test(ref.pmid) && `PMID ${ref.pmid}`]
        .filter(Boolean).join(', ');
      const link = node('a', ref.title || identifiers);
      link.href = href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      const item = node('li');
      item.append(link);
      if (ref.year) item.append(node('span', ` (${ref.year})`));
      if (ref.title) item.append(node('span', ' · ' + identifiers));
      list.append(item);
    }
    if (list.children.length) {
      const panel = section(host, 'References');
      panel.id = 'studio-sec-references';
      panel.append(list);
      if (typeof pkg.citation_note === 'string' && pkg.citation_note)
        panel.append(node('p', pkg.citation_note));
    }
  }

  function overview(host, data, options, animate) {
    const {packages, completed, failureRows, aims, tables} = data;
    const pendingControlPlans = asList(data.controlPlaneData?.plans).filter(plan =>
      ['awaiting_review', 'awaiting_approval', 'awaiting_offline', 'approved',
        'queued', 'running'].includes(plan?.status));
    if (pendingControlPlans.length) {
      const pending = section(host, pendingControlPlans.some(p =>
        ['awaiting_review', 'awaiting_approval'].includes(p.status))
        ? 'Plan awaiting approval' : 'Active workflow');
      const first = pendingControlPlans[0];
      const opLabel = operationLabel(first.operation);
      pending.append(pill(first.status, workflowStatus[first.status] || humanize(first.status)));
      pending.append(node('p', first.objective || opLabel));
      const actions = node('div');
      actions.className = 'studio-result-actions';
      const openWorkflows = button('Open Plan & run', () => options.navigate?.('workflows'));
      openWorkflows.className = '';
      openWorkflows.dataset.primary = 'true';
      actions.append(openWorkflows);
      const cp = data.controlPlaneData, batch = publicBatch(cp);
      if (batch.length && options.approveBatch) {
        const rows = batch.map(ref => {
          const plan = cp.plans.find(item => item.plan_id === ref.plan_id && item.plan_sha256 === ref.plan_sha256);
          return [plan?.objective || ref.plan_id, ref.plan_sha256];
        });
        pending.append(disclosure('Review pending public plans',
          tableView(['Plan', 'Frozen SHA-256'], rows, 'Pending public plans in execution order')));
        const all = button(`Approve & Run All Pending (${batch.length})`, async () => {
          all.disabled = true;
          try {
            const message = await options.approveBatch();
            options.message?.(message, false);
          }
          catch (error) { options.message?.(error.message || 'The batch could not be started.', true); }
          finally { all.disabled = false; }
        });
        actions.append(all);
      }
      pending.append(actions);
    }
    const pkg = packages[0];
    const hasReport = reportSummary(host, pkg, data, options);
    if (hasReport) reportReferences(host, pkg);
    let report = false;
    if (hasReport) {
      const runHost = node('div');
      if (pluginRunReport(runHost, data, options, animate)) {
        host.append(disclosure('Latest run summary', runHost));
        report = true;
      }
    } else {
      report = pluginRunReport(host, data, options, animate);
    }
    const qcRows = tables.find(({table}) => table.caption === 'Single-cell QC')?.table.rows;
    const metrics = Object.fromEntries(asList(qcRows).filter(Array.isArray));
    const composition = tables.find(({table}) => table.caption === 'Composition')?.table.rows;
    const input = Number.isFinite(metrics.cells_input) && Number.isFinite(metrics.cells_retained)
      ? ['Cells retained / input', metrics.cells_retained, ' / ' + cellText(metrics.cells_input)] : null;
    const inventory = completed.find(run => Number.isFinite(run.metrics?.genes))?.metrics;
    const figures = [
      input,
      inventory && ['Features', inventory.genes],
      Number.isFinite(inventory?.profiles) && ['Profiles', inventory.profiles],
      composition?.length && ['Biological units by condition', composition.map(([group, count]) => `${group} ${cellText(count)}`).join(' · ')],
    ].filter(Boolean);
    if (figures.length && !report && !hasReport) host.append(metricsView(figures, animate));
    if (failureRows.length) {
      const diag = disclosure(`Execution diagnostics (${failureRows.length} failed ${failureRows.length === 1 ? 'attempt' : 'attempts'})`,
        button('Inspect in Workflows', () => options.navigate?.('workflows')));
      host.append(diag);
    }
    if (!hasReport && aims.length) {
      const content = node('div');
      for (const aim of aims) {
        const row = node('div');
        row.className = 'studio-cp-meta';
        row.append(node('h4', aim.question || aim.aim_id), pill(aim.status, scientificTermLabel(aim.status || 'recorded')));
        content.append(row);
        if (typeof aim.estimand === 'string' && aim.estimand.trim()) {
          content.append(node('p', 'Estimand: ' + aim.estimand.trim()));
        }
        const exps = asList(aim.competing_explanations);
        if (exps.length) {
          content.append(tableView(
            ['Alternative explanation', 'Discriminating check'],
            exps.map(explanation => [
              explanation.hypothesis || explanation.explanation || explanation.description || explanation.explanation_id || '—',
              explanation.discriminating_check || '—',
            ]),
            'Competing explanations',
          ));
        }
      }
      const actions = node('div');
      actions.className = 'studio-result-actions';
      actions.append(button('Review aims in Workflows', () => options.navigate?.('workflows')));
      content.append(actions);
      host.append(disclosure('Aims and competing explanations', content));
    }
    if (!hasReport) reportReferences(host, pkg);
    if (!host.children.length) {
      const next = section(host, 'Investigation');
      next.append(node('p', tables.length ? 'Numerical results are available.' : 'Review the workflow to see what is ready to run.'),
        tables.length ? button('View findings', () => options.navigate?.('findings')) :
          button('Open Workflows', () => options.navigate?.('workflows')));
    }
  }

  function findingTables(host, tables) {
    for (const {table, run} of tables) {
      const card = section(host, table.caption);
      const duplicates = tables.some(item => item.table !== table && item.table.caption === table.caption);
      if (duplicates && run?.run_id) card.append(node('p', 'Run ' + run.run_id.slice(0, 8)));
      card.append(interactiveTableView(table.columns, table.rows, table.caption, {totalRows: table.total_rows}));
      if (run?.probability_bounds_status === 'verified')
        card.append(disclosure('Probability check', node('p', 'Verified 0 ≤ p ≤ q ≤ 1.')));
    }
  }

  function findings(host, data, options) {
    findingTables(host, data.tables);
    if (!data.tables.length) {
      const panel = section(host, 'Findings');
      panel.append(node('p', 'No numerical results are available yet.'));
      if (data.failureRows.length && data.controlPlane) {
        panel.append(button('Inspect diagnostics in Workflows', () => options?.navigate?.('workflows')));
      }
    }
  }

  function plotlySource(options, plotly) {
    if (!plotly || options?.allowPlotly === false) return null;
    if (typeof options?.plotlyFrame === 'function') return options.plotlyFrame(plotly);
    return options?.allowPlotly === true ? plotly : null;
  }

  function chartData(table) {
    const rows = table.rows.filter(Array.isArray);
    const validCount = value => Number.isSafeInteger(value) && value >= 0;
    if (table.caption === 'QC retention by group') return {title: 'Cell retention (%)', ceiling: 100,
      values: rows.map(([name, input, retained]) => ({
        name, value: validCount(retained) && validCount(input) && input > 0 && retained <= input
          ? 100 * retained / input : null,
        note: `${cellText(retained)} of ${cellText(input)} cells retained`,
      }))};
    if (table.caption === 'Doublet predictions') return {title: 'Predicted doublets (%)', ceiling: 100,
      values: rows.map(([name, cells, predictions, rate]) => ({
        name, value: Number.isFinite(rate) && rate >= 0 && rate <= 1 ? 100 * rate : null,
        note: validCount(predictions) && validCount(cells) && predictions <= cells
          ? `${cellText(predictions)} of ${cellText(cells)} cells flagged` : '',
      }))};
    if (table.caption === 'Composition effects') {
      const required = ['Cell type', 'Covariate', 'Coefficient'];
      const reqIndices = required.map(name => table.columns.indexOf(name));
      if (reqIndices.includes(-1)) return null;
      const lowerIndex = table.columns.indexOf('Credible interval lower');
      const upperIndex = table.columns.indexOf('Credible interval upper');
      if ((lowerIndex === -1) !== (upperIndex === -1)) return null;
      const pipIndex = table.columns.indexOf('Posterior inclusion probability');
      const selIndex = table.columns.indexOf('Selected');
      return {title: 'scCODA relative log coefficients', composition: true, values: rows.map(row => {
        const [type, covariate, value] = reqIndices.map(index => row[index]);
        const pip = pipIndex !== -1 ? row[pipIndex] : null;
        const selected = selIndex !== -1 ? row[selIndex] : null;
        const lower = lowerIndex !== -1 ? row[lowerIndex] : null;
        const upper = upperIndex !== -1 ? row[upperIndex] : null;
        return {name: `${type} · ${covariate}`, value, selected,
          interval: Number.isFinite(lower) && Number.isFinite(upper) && lower <= value && value <= upper
            ? [lower, upper] : null,
          note: Number.isFinite(pip) && pip >= 0 && pip <= 1 ? `PIP ${cellText(pip)}` : '',
        };
      })};
    }
    if (table.caption === 'Expression audit') return {title: 'Nonzero features per profile', values: rows
      .filter(([metric]) => /^nonzero_features_(p25|p75|median)$/.test(metric))
      .map(([metric, value]) => ({name: humanize(metric.replace('nonzero_features_', '')), value}))};
    return null;
  }

  function receiptChart(parent, table, options, plotly) {
    const frameSource = plotlySource(options, plotly);
    const chart = chartData(table);
    const rows = chart ? chart.values.filter(({value}) => Number.isFinite(value)) : [];
    const hasSvg = Boolean(chart && rows.length);
    if (!hasSvg && !frameSource) return false;
    const title = chart?.title || table.caption;
    const canConvert = hasSvg && chart.composition && rows.every(({value, interval}) => interval &&
      [value, ...interval].map(Math.exp).every(result => Number.isFinite(result) && result > 0));
    const card = section(parent, title, 'studio-session-card studio-chart');
    const area = node('div'), tip = node('p');
    area.className = 'studio-chart-area';
    tip.className = 'studio-chart-tip';
    tip.setAttribute('role', 'tooltip');
    tip.hidden = true;
    const add = (tag, attrs, text) => {
      const element = root.document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, String(value));
      if (text !== undefined) element.textContent = text;
      return element;
    };
    const render = ratio => {
      const transform = ratio ? Math.exp : value => value;
      const neutral = ratio ? 1 : 0;
      const all = rows.flatMap(({value, interval}) => [value, ...(interval || [])].map(transform));
      const smallest = Math.min(neutral, ...all);
      const largest = Math.max(neutral, chart.ceiling || neutral, ...all);
      const scale = Math.max(Math.abs(smallest), Math.abs(largest), 1);
      const offset = value => 212 + 344 * (value / scale - smallest / scale) /
        ((largest / scale - smallest / scale) || 1);
      const svgTitle = ratio ? 'scCODA relative fold ratios' : chart.title;
      const height = rows.length * 30 + 28;
      const svg = add('svg', {viewBox: `0 0 720 ${height}`, role: 'group', 'aria-label': svgTitle, 'data-studio-chart': 'receipt'});
      const format = value => cellText(value) + (ratio ? '×' : chart.ceiling === 100 ? '%' : '');
      svg.append(add('title', {}, svgTitle), add('line', {
        x1: offset(neutral), x2: offset(neutral), y1: 6, y2: height - 19, class: 'studio-chart-axis',
      }), add('text', {x: offset(neutral), y: height - 3, 'text-anchor': 'middle'}, format(neutral)));
      rows.forEach(({name, value, interval, note, selected}, index) => {
        const y = 22 + index * 30, middle = y - 4;
        const measure = transform(value);
        const span = interval?.map(transform);
        const axisX = offset(neutral), valueX = offset(measure);
        const color = measure < neutral ? 'studio-chart-negative' : 'studio-chart-positive';
        const description = [name, format(measure), span ? `Interval ${format(span[0])} to ${format(span[1])}` : '',
          note, typeof selected === 'boolean' ? (selected ? 'Selected' : 'Unselected') : ''].filter(Boolean).join(' · ');
        const mark = add('g', {tabindex: 0, role: 'img', 'aria-label': description, class: 'studio-chart-mark'});
        mark.append(add('rect', {x: 0, y: y - 18, width: 720, height: 27, fill: 'transparent'}));
        if (chart.composition) {
          mark.append(add('line', {x1: axisX, x2: valueX, y1: middle, y2: middle, class: 'studio-chart-axis'}));
          if (span) mark.append(add('line', {x1: offset(span[0]), x2: offset(span[1]), y1: middle,
            y2: middle, stroke: 'currentColor', 'stroke-width': 2}));
          mark.append(add('circle', {cx: valueX, cy: middle, r: selected ? 6 : 4, class: color}));
        } else {
          mark.append(add('rect', {x: Math.min(axisX, valueX), y: y - 12,
            width: Math.max(1.5, Math.abs(valueX - axisX)), height: 14, rx: 3, class: color}));
        }
        mark.append(add('text', {x: 8, y}, String(name).slice(0, 30)),
          add('text', {x: 576, y}, format(measure)));
        const show = () => { tip.textContent = description; tip.hidden = false; };
        const hide = () => { tip.hidden = true; };
        mark.addEventListener('pointerenter', show);
        mark.addEventListener('pointerleave', hide);
        mark.addEventListener('focus', show);
        mark.addEventListener('blur', hide);
        mark.addEventListener('keydown', event => { if (event.key === 'Escape') hide(); });
        svg.append(mark);
      });
      tip.hidden = true;
      area.replaceChildren(svg, tip);
    };
    const plot = node('div');
    card.append(plot, disclosure('Numeric sidecar', node('p', 'Derived from verified numeric receipt table'),
      tableView(table.columns, table.rows, table.caption)));
    showFigure(parent, plot, title, frameSource, () => {
      if (!hasSvg) {
        plot.append(node('p', 'Interactive figure unavailable; inspect the numeric sidecar below.'));
        return;
      }
      if (canConvert) {
        const controls = node('div');
        controls.className = 'studio-chart-controls';
        controls.setAttribute('role', 'group');
        controls.setAttribute('aria-label', 'Effect scale');
        const select = ratio => {
          log.setAttribute('aria-pressed', String(!ratio));
          fold.setAttribute('aria-pressed', String(ratio));
          render(ratio);
        };
        const log = button('Log coefficient', () => select(false));
        const fold = button('Fold ratio', () => select(true));
        controls.append(log, fold);
        plot.append(controls);
        select(false);
      } else render(false);
      plot.append(area);
    });
    return true;
  }

  function receiptPlotPath(data, run, index) {
    const route = run?.plotly_paths?.[String(index)];
    if (typeof route !== 'string') return null;
    const match = /^\/api\/scientific\/adaptive\/([a-f0-9]{32})\/receipt-plot\/([a-f0-9]{32})\/(0|[1-9]\d{0,4})\/[a-f0-9]{64}\/plotly$/.exec(route);
    return match?.[0] === route && match[1] === data.sessionId &&
      match[2] === run.run_id && match[3] === String(index) ? route : null;
  }

  function controlPlaneFigurePath(data, run, fig) {
    if (typeof fig?.download_path !== 'string' || !digest(fig?.sha256)) return null;
    const match = /^\/api\/scientific\/adaptive\/([a-f0-9]{32})\/control-plane\/figure\/([a-f0-9]{32})\/([a-f0-9]{64})\.png$/.exec(fig.download_path);
    return match?.[0] === fig.download_path && match[1] === data.sessionId &&
      match[2] === run.run_id && match[3] === fig.sha256 ? fig.download_path : null;
  }

  function controlPlanePlotlyPath(data, run, route) {
    if (typeof route !== 'string') return null;
    const match = /^\/api\/scientific\/adaptive\/([a-f0-9]{32})\/receipt-plot\/([a-f0-9]{32})\/(0|[1-9]\d{0,4})\/[a-f0-9]{64}\/plotly$/.exec(route);
    return match?.[0] === route && match[1] === data.sessionId &&
      match[2] === run.run_id ? route : null;
  }

  function mountControlPlanePng(host, target, title, url, options) {
    const image = node('img');
    image.className = 'studio-retained-figure';
    image.alt = title;
    if (!options?.artifact) {
      image.src = url;
      target.replaceChildren(image);
      return;
    }
    const {abort, urls} = figureGallery(host);
    const status = node('p', 'Loading the verified figure…');
    status.setAttribute('role', 'status');
    target.replaceChildren(status);
    options.artifact(url, 'image/png', abort.signal).then(blob => {
      if (abort.signal.aborted) return;
      image.src = root.URL.createObjectURL(blob);
      urls.push(image.src);
      target.replaceChildren(image);
    }).catch(error => {
      if (!abort.signal.aborted)
        status.textContent = error.message || 'The verified figure is unavailable.';
    });
  }

  function figures(host, data, options) {
    let shown = 0;
    const coveredTables = new Set();
    const cards = [];
    for (const run of data.completed) {
      for (const fig of asList(run.figures)) {
        const pngUrl = controlPlaneFigurePath(data, run, fig);
        const plotlyUrl = controlPlanePlotlyPath(data, run, fig.plotly_path);
        if (!pngUrl && !plotlyUrl && !fig.png_oversized) continue;
        const title = typeof fig.title === 'string' && fig.title ? fig.title : humanize(run.operation || 'Figure');
        const frameSource = plotlySource(options, plotlyUrl);
        const card = section(host, title, 'studio-session-card studio-table-card');
        if (typeof fig.figure_port === 'string') card.dataset.figurePort = fig.figure_port;
        if (Number.isInteger(fig.figure_index)) card.dataset.figureIndex = String(fig.figure_index);
        if (typeof fig.subtitle === 'string' && fig.subtitle &&
            fig.subtitle !== 'Governed Tier 2 exploratory summary (L1 execution evidence only)' &&
            fig.subtitle !== 'Bounded Tier 1 L1 execution summary') {
          card.append(node('p', fig.subtitle));
        }
        const plotHost = node('div');
        card.append(plotHost);
        const showFallback = () => {
          if (pngUrl) mountControlPlanePng(host, plotHost, title, pngUrl, options);
          else plotHost.replaceChildren(node('p', fig.png_oversized
            ? 'Host-rendered PNG exceeds the 8 MiB inline preview limit; inspect the numeric sidecar below.'
            : 'Verified raster figure unavailable; inspect the numeric sidecar below.'));
        };
        showFigure(host, plotHost, title, frameSource, showFallback);
        if (frameSource && pngUrl) {
          const rasterHost = node('div');
          const rasterPanel = disclosure(
            fig.host_rendered === true ? 'Host-rendered figure (PNG)' : 'Retained figure (PNG)', rasterHost);
          rasterPanel.ontoggle = () => {
            if (!rasterPanel.open || rasterPanel.dataset.loaded) return;
            rasterPanel.dataset.loaded = 'true';
            mountControlPlanePng(host, rasterHost, title, pngUrl, options);
          };
          card.append(rasterPanel);
        }
        const actions = node('div');
        actions.className = 'studio-result-actions';
        if (pngUrl || frameSource) {
          actions.append(button('Expand', () => openFullscreenFigure({
            title, frameSource, pngUrl, options,
          })));
        }
        if (pngUrl) {
          actions.append(button('Download PNG', async () => {
            const filename = (title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'figure') + '.png';
            if (!options?.artifact) {
              const link = node('a');
              link.href = pngUrl;
              link.download = filename;
              link.click();
              return;
            }
            try { downloadStudioBlob(await options.artifact(pngUrl, 'image/png'), filename); }
            catch (error) { options.message?.(error.message || 'Figure download unavailable.', true); }
          }));
        }
        if (actions.children.length) card.append(actions);
        if (verifiedTable(fig.table)) {
          card.append(disclosure('Numeric sidecar',
            interactiveTableView(fig.table.columns, fig.table.rows, title, {totalRows: fig.table.total_rows})));
        }
        cards.push({card, title});
        if (Number.isInteger(fig.table_index)) coveredTables.add(`${run.run_id}:${fig.table_index}`);
        shown++;
      }
    }
    if (cards.length >= 4 && typeof host.prepend === 'function') {
      const bar = node('div');
      bar.className = 'studio-figure-filter-bar';
      const filterInput = node('input');
      filterInput.type = 'search';
      filterInput.className = 'studio-figure-filter';
      filterInput.placeholder = `Filter ${cards.length} figures…`;
      filterInput.setAttribute('aria-label', 'Filter figures');
      const count = node('span', `${cards.length} figures`);
      count.className = 'studio-table-count';
      filterInput.oninput = () => {
        const q = (filterInput.value || '').trim().toLowerCase();
        let visible = 0;
        for (const item of cards) {
          const match = !q || item.title.toLowerCase().includes(q);
          item.card.hidden = !match;
          if (match) visible++;
        }
        count.textContent = q ? `Showing ${visible} of ${cards.length} figures` : `${cards.length} figures`;
      };
      bar.append(filterInput, count);
      host.prepend(bar);
    }
    for (const {table, run, index} of data.tables) {
      if (run?.run_id && coveredTables.has(`${run.run_id}:${index}`)) continue;
      if (receiptChart(host, table, options, receiptPlotPath(data, run, index))) shown++;
    }
    for (const run of data.completed) {
      if (typeof run.figure_preview !== 'string' || run.figure_preview.length > 524288
          || !/^data:image\/png;base64,[A-Za-z0-9+/]+=*$/i.test(run.figure_preview)) continue;
      const image = node('img');
      image.src = run.figure_preview;
      image.alt = 'Retained figure from ' + humanize(run.operation);
      image.className = 'studio-figure-preview';
      section(host, humanize(run.operation)).append(image);
      shown++;
    }
    if (!shown) section(host, 'Figures').append(node('p', 'No verified figures are available.'));
  }

  function downloadStudioBlob(blob, filename) {
    const url = root.URL.createObjectURL(blob);
    const link = node('a');
    link.href = url;
    link.download = filename;
    link.click();
    root.setTimeout(() => root.URL.revokeObjectURL(url), 1000);
  }

  function copyCode(label, text, pre) {
    return button(label, async event => {
      try { await root.navigator.clipboard.writeText(text); event.target.textContent = 'Copied'; }
      catch (_) { pre.tabIndex = 0; pre.focus(); }
    });
  }

  function recordedRunCode(host, data) {
    if (!data.runs.length) return;
    const panel = section(host, 'Recorded executions');
    const plans = asList(data.plugin.plans);
    const cpPlans = asList(data.controlPlaneData?.plans);
    for (const run of data.runs) {
      const plan = plans.find(candidate => candidate.plan_id === run.plan_id);
      const cpPlan = cpPlans.find(candidate => candidate.plan_id === run.plan_id);
      const request = digest(plan?.plan_sha256) && plan.plan_id
        ? {tool: data.controlPlane ? 'submit_reviewed_run' : 'execute_reviewed_plan', arguments: {
          session_id: data.sessionId, plan_id: plan.plan_id, plan_sha256: plan.plan_sha256,
        }} : undefined;
      const record = {
        format: 'devbench.studio-code-record/1',
        operation: run.operation,
        status: run.status,
        run_id: run.run_id,
        plan_id: run.plan_id,
        plan_sha256: plan?.plan_sha256,
        inputs: plan?.inputs,
        settings: plan?.design_summary,
        runtime: plan?.runtime,
        execution_request: request,
        replay_bundle_sha256: run.replay_bundle_sha256,
        execution_steps: run.tool_receipts,
      };
      const facts = [
        cpPlan?.objective ? ['Objective', cpPlan.objective] : null,
        ['Operation', operationLabel(record.operation)],
        ['Run ID', record.run_id],
        ['Status', sentenceCase(record.status)],
      ].filter(Boolean);
      if (request && !data.controlPlane) facts.push(['DevHarness tool', request.tool]);
      else if (request) facts.push(['Execution method', 'Reviewed sandboxed run']);
      const headingText = cpPlan?.objective || operationLabel(run.operation || 'Analysis');
      const outline = disclosure(headingText +
        (run.run_id ? ' · ' + run.run_id.slice(0, 8) : '') +
        (run.status ? ' (' + sentenceCase(run.status) + ')' : ''));
      outline.open = run === data.runs[0];
      outline.append(tableView(['Field', 'Recorded value'], facts, 'Execution identity'));
      if (digest(record.plan_sha256)) outline.append(digestButton('Frozen plan', record.plan_sha256,
        {plan_sha256: record.plan_sha256, step_id: run.operation}));
      if (digest(record.replay_bundle_sha256)) outline.append(digestButton(
        'Replay bundle SHA-256', record.replay_bundle_sha256, {artifact_sha256: record.replay_bundle_sha256}));
      const text = JSON.stringify(record, null, 2), pre = node('pre', text);
      outline.append(disclosure('Run record JSON', pre, copyCode('Copy run record', text, pre),
        button('Download run record', () => downloadStudioBlob(
          new Blob([text + '\n'], {type: 'application/json'}), 'devharness-run-record.json',
        ))));
      panel.append(outline);
    }
  }

  function formatRuntimeLabel(runtime) {
    if (!runtime) return null;
    if (typeof runtime === 'string') return runtime;
    if (typeof runtime === 'object') {
      return runtime.oci_image_digest
        || [runtime.pool && sentenceCase(runtime.pool),
          Number.isFinite(runtime.memory_mb) && `${runtime.memory_mb} MiB`,
          Number.isFinite(runtime.deadline_sec) && `${runtime.deadline_sec}s timeout`].filter(Boolean).join(' · ')
        || JSON.stringify(runtime);
    }
    return String(runtime);
  }

  function controlPlaneCodeView(host, data, options) {
    const cpPlansChrono = asList(data.controlPlaneData?.plans).slice().reverse();
    const pluginPlans = asList(data.plugin.plans);
    const failedStates = new Set(['failed', 'cancelled', 'interrupted', 'aborted']);
    const primaryPlans = cpPlansChrono.filter(plan => !failedStates.has(plan?.status));
    const failedPlans = cpPlansChrono.filter(plan => failedStates.has(plan?.status));

    const renderCodeStep = (plan, stepNumber, openByDefault) => {
      const pluginPlan = pluginPlans.find(candidate => candidate.plan_id === plan.plan_id);
      const run = data.runs.find(candidate => candidate.plan_id === plan.plan_id);
      const titleText = (typeof plan.objective === 'string' && plan.objective.trim())
        ? plan.objective.trim() : operationLabel(plan.operation || 'Analysis');
      const code = plan.exploratory_code;
      const hasScript = Boolean(code && typeof code.source_code === 'string' && code.source_code);
      const lang = code?.language || 'python';
      const ext = lang.toLowerCase() === 'r' ? '.R' : '.py';
      const slug = titleText.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 32) || 'script';

      const entry = disclosure(`Step ${stepNumber}: ${titleText}`);
      entry.className += ' studio-code-step';
      entry.open = openByDefault;

      const meta = node('div');
      meta.className = 'studio-cp-meta';
      meta.append(pill(plan.status, workflowStatus[plan.status] || sentenceCase(plan.status)));
      if (hasScript) {
        meta.append(node('span', sentenceCase(lang)));
      } else if (plan.kernel?.kernel_id) {
        meta.append(node('span', 'Curated kernel · ' + sentenceCase(plan.kernel.kernel_id)));
      }
      if (plan.status === 'completed' && plan.receipt) {
        const figCount = asList(plan.receipt.figures).length;
        const tblCount = asList(plan.receipt.summary_tables).length;
        const outCount = Object.keys(plan.receipt.outputs || {}).length;
        const produced = [
          figCount ? `${figCount} ${figCount === 1 ? 'figure' : 'figures'}` : null,
          tblCount ? `${tblCount} ${tblCount === 1 ? 'table' : 'tables'}` : null,
          !figCount && !tblCount && outCount ? `${outCount} verified ${outCount === 1 ? 'output' : 'outputs'}` : null,
        ].filter(Boolean).join(' · ');
        if (produced) meta.append(node('span', produced));
      }
      entry.append(meta);

      if (failedStates.has(plan.status) && (plan.failure_diagnostics?.summary || plan.error || plan.blocker)) {
        const err = node('p', plan.failure_diagnostics?.summary || humanize(plan.error || plan.blocker));
        err.className = 'studio-cp-blocker';
        entry.append(err);
      }

      if (hasScript) {
        const pre = controlPlaneCodeBlock(code.source_code, `Step ${stepNumber} script source`);
        const toolbar = node('div');
        toolbar.className = 'studio-result-actions';
        toolbar.append(
          copyCode('Copy script', code.source_code, pre),
          button('Download script', () => downloadStudioBlob(
            new Blob([code.source_code], {type: 'text/plain'}),
            `step-${stepNumber}-${slug}${ext}`,
          )),
        );
        entry.append(toolbar, pre);
      } else if (plan.kernel) {
        const paramRows = Object.entries(plan.kernel.parameters || {}).map(([k, v]) => [
          columnLabel(k),
          typeof v === 'object' ? JSON.stringify(v) : String(v),
        ]);
        const kernelRows = [
          ['Kernel', sentenceCase(plan.kernel.kernel_id || plan.operation || 'Kernel')],
          plan.kernel.version ? ['Version', String(plan.kernel.version)] : null,
          ...paramRows,
        ].filter(Boolean);
        entry.append(tableView(['Setting', 'Value'], kernelRows, 'Kernel & parameters'));
      }

      const planSha = plan.plan_sha256 || pluginPlan?.plan_sha256;
      const runtimeText = formatRuntimeLabel(pluginPlan?.runtime) || plan.runtime_pin?.oci_image_digest;
      const inputNames = asList(plan.inputs).length
        ? asList(plan.inputs).map(i => i.name || i.port || i.role).filter(Boolean).join(', ')
        : asList(pluginPlan?.inputs).map(i => i.name || i.port || i.role).filter(Boolean).join(', ');
      const outputLabels = plan.receipt
        ? [
          ...asList(plan.receipt.figures).map(f => f.title).filter(Boolean),
          ...Object.keys(plan.receipt.outputs || {}).map(scientificTermLabel),
        ].filter(Boolean)
        : [];
      const uniqueOutputs = Array.from(new Set(outputLabels)).slice(0, 6).join(', ');

      const metaRows = [
        ['Operation', operationLabel(plan.operation || 'Analysis')],
        run?.run_id || plan.run_id ? ['Run ID', run?.run_id || plan.run_id] : null,
        ['Plan ID', plan.plan_id || '—'],
        inputNames ? ['Inputs', inputNames] : null,
        uniqueOutputs ? ['Outputs', uniqueOutputs] : null,
        runtimeText ? ['Runtime', runtimeText] : null,
      ].filter(Boolean);

      const metadata = disclosure('Execution metadata & hashes',
        tableView(['Field', 'Recorded value'], metaRows, 'Execution metadata'));

      const hashActions = node('div');
      hashActions.className = 'studio-result-actions';
      if (hasScript && digest(code.script_sha256)) {
        hashActions.append(digestButton('Script SHA-256', code.script_sha256, {
          artifact_sha256: code.script_sha256, step_id: plan.operation, delivery_status: 'verified',
        }));
      }
      if (digest(planSha)) {
        hashActions.append(digestButton('Plan SHA-256', planSha, {
          plan_sha256: planSha, step_id: plan.operation,
        }));
      }
      const replaySha = run?.replay_bundle_sha256 || plan.receipt?.replay_bundle_sha256;
      if (digest(replaySha)) {
        hashActions.append(digestButton('Replay bundle SHA-256', replaySha, {
          artifact_sha256: replaySha, step_id: 'Replay bundle',
        }));
      }
      if (hashActions.children.length) metadata.append(hashActions);

      const request = digest(planSha) && plan.plan_id
        ? {tool: 'submit_reviewed_run', arguments: {
          session_id: data.sessionId, plan_id: plan.plan_id, plan_sha256: planSha,
        }} : undefined;
      const record = {
        format: 'devbench.studio-code-record/1',
        operation: plan.operation,
        status: run?.status || plan.status,
        run_id: run?.run_id || plan.run_id,
        plan_id: plan.plan_id,
        plan_sha256: planSha,
        inputs: pluginPlan?.inputs || plan.inputs,
        settings: pluginPlan?.design_summary,
        runtime: pluginPlan?.runtime || plan.runtime_pin,
        execution_request: request,
        replay_bundle_sha256: replaySha,
        execution_steps: run?.tool_receipts,
      };
      const recordText = JSON.stringify(record, null, 2);
      const recordPre = node('pre', recordText);
      const recordActions = node('div');
      recordActions.className = 'studio-result-actions';
      recordActions.append(
        copyCode('Copy run record', recordText, recordPre),
        button('Download run record', () => downloadStudioBlob(
          new Blob([recordText + '\n'], {type: 'application/json'}),
          `step-${stepNumber}-run-record.json`,
        )),
      );
      metadata.append(disclosure('Run record JSON', recordActions, recordPre));
      entry.append(metadata);
      return entry;
    };

    if (primaryPlans.length) {
      const panel = section(host, 'Analysis scripts');
      const intro = node('p', 'Exact scripts executed in the local sandbox for this investigation, in execution order.');
      intro.className = 'field-note';
      panel.append(intro);
      primaryPlans.forEach((plan, index) => {
        panel.append(renderCodeStep(plan, index + 1, index === 0));
      });
    }
    if (failedPlans.length) {
      const failedPanel = disclosure(`Failed script attempts (${failedPlans.length})`);
      failedPanel.open = primaryPlans.length === 0;
      failedPlans.forEach((plan, index) => {
        failedPanel.append(renderCodeStep(plan, primaryPlans.length + index + 1, false));
      });
      host.append(failedPanel);
    }

    const images = new Set([data.plugin.mounted_image_id,
      ...data.packages.flatMap(pkg => asList(pkg.provenance_summary?.runtime))].filter(Boolean));
    const pkgWithReplay = data.packages.find(pkg => typeof pkg?.replay_script === 'string' && pkg.replay_script);
    if (images.size || pkgWithReplay) {
      const envChildren = [];
      if (images.size) {
        envChildren.push(node('p', 'All scripts ran offline inside this pinned container image:'));
        for (const image of images) envChildren.push(node('code', image));
      }
      if (pkgWithReplay) {
        const expectedRoot = digest(pkgWithReplay.root_sha256) ? pkgWithReplay.root_sha256 : '<sha256>';
        const cmd = `python replay_bundle/replay.py --expected-root ${expectedRoot}`;
        const cmdPre = node('pre', cmd);
        envChildren.push(
          node('p', 'To verify or replay the complete package locally, export the Research Package (.zip) from the header, extract it, and run:'),
          cmdPre,
          copyCode('Copy replay command', cmd, cmdPre),
          disclosure('View replay_bundle/replay.py', node('pre', pkgWithReplay.replay_script)),
        );
      }
      host.append(disclosure('Package replay & runtime environment', ...envChildren));
    }

    for (const run of data.runs) {
      if (run.nextflow_trace) host.append(disclosure('nextflow-trace.tsv', node('pre', run.nextflow_trace)));
    }
    if (data.completed.length && options.navigate)
      host.append(button('View evidence', () => options.navigate('evidence')));
    if (!host.children.length) section(host, 'Code').append(node('p', 'No recorded code is available.'));
  }

  function codeView(host, data, options) {
    if (data.controlPlane && asList(data.controlPlaneData?.plans).length) {
      controlPlaneCodeView(host, data, options);
      return;
    }
    recordedRunCode(host, data);
    const cpScripts = asList(data.controlPlaneData?.plans).filter(plan =>
      typeof plan?.exploratory_code?.source_code === 'string' && plan.exploratory_code.source_code);
    if (cpScripts.length) {
      const panel = section(host, 'Frozen exploratory scripts');
      cpScripts.forEach((plan, index) => {
        const code = plan.exploratory_code;
        const lang = code.language || 'python';
        const ext = lang.toLowerCase() === 'r' ? '.R' : '.py';
        const pre = controlPlaneCodeBlock(code.source_code, 'Frozen exploratory script');
        const toolbar = node('div');
        toolbar.className = 'studio-result-actions';
        toolbar.append(
          copyCode('Copy script', code.source_code, pre),
          button('Download script', () => downloadStudioBlob(
            new Blob([code.source_code], {type: 'text/plain'}),
            `plan-${String(plan.plan_id || 'script').slice(0, 8)}${ext}`,
          )),
        );
        if (digest(code.script_sha256)) {
          toolbar.append(digestButton('Script SHA-256', code.script_sha256, {
            artifact_sha256: code.script_sha256, step_id: plan.operation, delivery_status: 'verified',
          }));
        }
        const titleText = (typeof plan.objective === 'string' && plan.objective.trim())
          ? plan.objective.trim() : operationLabel(plan.operation || 'Exploratory script');
        const entry = disclosure(`${titleText} · ${String(plan.plan_id || '').slice(0, 8)} (${sentenceCase(lang)})`,
          toolbar, pre);
        entry.open = index === 0;
        panel.append(entry);
      });
    }
    const recorded = asList(data.plugin.plans);
    const cpPlansList = asList(data.controlPlaneData?.plans);
    const plans = recorded.length ? section(host, 'Frozen plans') : null;
    for (const plan of recorded) {
      const cpPlan = cpPlansList.find(candidate => candidate.plan_id === plan.plan_id);
      const runtimeText = formatRuntimeLabel(plan.runtime);
      const summaryRows = [
        cpPlan?.objective ? ['Objective', cpPlan.objective] : null,
        ['Operation', operationLabel(plan.operation || 'Plan')],
        ['Plan ID', plan.plan_id || '—'],
        asList(plan.inputs).length
          ? ['Inputs', asList(plan.inputs).map(i => i.name || i.port || i.role).filter(Boolean).join(', ')]
          : null,
        runtimeText ? ['Runtime', runtimeText] : null,
      ].filter(Boolean);
      const text = JSON.stringify(plan, null, 2);
      const pre = node('pre', text);
      const headingText = cpPlan?.objective || operationLabel(plan.operation || 'Plan');
      const card = disclosure(`${headingText} · ${String(plan.plan_id || '').slice(0, 8)}`,
        tableView(['Field', 'Recorded value'], summaryRows, 'Frozen plan summary'));
      if (digest(plan.plan_sha256)) {
        card.append(digestButton('Plan SHA-256', plan.plan_sha256, {
          plan_sha256: plan.plan_sha256, step_id: plan.operation,
        }));
      }
      card.append(disclosure('Raw plan JSON', copyCode('Copy plan JSON', text, pre), pre));
      plans.append(card);
    }
    const images = new Set([data.plugin.mounted_image_id,
      ...data.packages.flatMap(pkg => asList(pkg.provenance_summary?.runtime))].filter(Boolean));
    if (images.size) host.append(disclosure('Pinned runtime', ...Array.from(images, image => node('code', image))));
    for (const pkg of data.packages) {
      if (pkg.replay_script) {
        const pre = node('pre', pkg.replay_script);
        host.append(disclosure('Retained replay script', pre,
          copyCode('Copy replay script', pkg.replay_script, pre),
          button('Download replay script', () => downloadStudioBlob(
            new Blob([pkg.replay_script], {type: 'text/plain'}), 'replay.py',
          ))));
      }
    }
    for (const run of data.runs) {
      if (run.nextflow_trace) host.append(disclosure('nextflow-trace.tsv', node('pre', run.nextflow_trace)));
    }
    if (data.completed.length && options.navigate)
      host.append(button('View evidence', () => options.navigate('evidence')));
    if (!host.children.length) section(host, 'Code').append(node('p', 'No recorded code is available.'));
  }

  function digestButton(title, checksum, record) {
    const control = button(title + ' · ', () => drawerController?.inspect(record));
    control.dataset.studioReceiptTrigger = 'true';
    const token = node('code', checksum.slice(0, 12));
    token.className = 'studio-mono';
    control.title = checksum;
    control.append(token);
    return control;
  }

  function motorDocuments(host, tab, view, options) {
    const workflow = view.shared_motor_umap;
    if (tab === 'code') {
      motorCode(host, view, options);
      const settings = workflow.parameters;
      if (settings) section(host, 'Run settings').append(tableView(
        ['Stage column', 'Annotation column', 'Counts layer'],
        [[settings.stage_column, settings.label_column, settings.counts_layer]], 'Run settings',
      ));
      const method = workflow.method || {}, umap = method.umap || {};
      const recorded = [
        ['Normalization', method.normalization], ['PCA components', method.pca_dimensions],
        ['Genes used for PCA', workflow.features], ['UMAP neighbors', umap.n_neighbors],
        ['UMAP minimum distance', umap.min_dist], ['Distance metric', umap.metric],
        ['UMAP seed', umap.seed],
      ].filter(([, value]) => value != null);
      if (recorded.length) section(host, 'Recorded fitting parameters').append(
        tableView(['Setting', 'Value'], recorded, 'Recorded fitting parameters'));
      if (digest(workflow.plan_sha256)) section(host, 'Frozen plan').append(
        digestButton('Plan SHA-256', workflow.plan_sha256, {
          plan_sha256: workflow.plan_sha256, step_id: 'Shared motor-neuron UMAP plan',
        }),
      );
      const url = motorArtifact(view, 'parameters');
      if (url) motorDownloads(host, view, options, ['parameters']);
      if (options.navigate) host.append(button('View evidence', () => options.navigate('evidence')));
      return;
    }
    const files = Object.entries(motorArtifacts).filter(([kind]) => motorArtifact(view, kind));
    if (files.length) {
      const panel = section(host, 'Verified artifacts');
      for (const [kind, [title]] of files) {
        const checksum = workflow.artifacts[kind].sha256;
        panel.append(digestButton(title, checksum, {
          artifact_sha256: checksum, step_id: 'Shared motor-neuron UMAP', delivery_status: 'verified',
        }));
      }
    } else section(host, 'Evidence').append(node('p', 'Verified artifacts appear after the workflow completes.'));
    host.append(disclosure('Research limits', node('p', 'Clinical release is disabled.'),
      ...(asList(workflow.limitations).length ? workflow.limitations : motorLimits).map(note => node('p', note))));
  }

  function motorCode(host, view, options) {
    const code = view.shared_motor_umap.code;
    if (!code) return;
    const recorded = section(host, 'Recorded entry point');
    recorded.append(node('code', code.entry_point));
    const runtime = code.runtime || {};
    if (runtime.python) recorded.append(node('p', 'Python ' + runtime.python));
    const sourceHash = runtime.implementation_sha256;
    if (digest(sourceHash)) recorded.append(digestButton('Implementation SHA-256',
      sourceHash, {artifact_sha256: sourceHash, step_id: 'Shared motor-neuron UMAP'}));
    if (asList(code.inputs).length) section(host, 'Frozen input order').append(
      tableView(['Stage', 'Input', 'SHA-256'], code.inputs.map(input =>
        [input.stage, input.name, input.sha256]), 'Frozen input order'));
    const versions = Object.entries(runtime.packages || {});
    if (versions.length) host.append(disclosure('Package versions', tableView(
      ['Package', 'Version'], versions, 'Recorded package versions')));
    if (!options.artifact) return;
    for (const [kind, title, filename] of [
      ['source', 'Verified implementation source', 'shared_motor_umap.py'],
      ['replay', 'Generated replay script', 'replay_shared_motor_umap.py'],
    ]) {
      const artifact = code[kind];
      const path = '/api/scientific/adaptive/' + view.session_id + '/motor-umap/code/' +
        kind + '/' + artifact?.sha256;
      if (!digest(artifact?.sha256) || artifact.url !== path) continue;
      const panel = section(host, title);
      if (kind === 'replay' && typeof code.command === 'string') {
        const command = node('pre', code.command);
        panel.append(node('p', 'The script checks input hashes and runtime versions before invoking the recorded entry point.'), command,
          copyCode('Copy replay command', code.command, command));
      }
      const preview = disclosure('Preview code', node('p', 'Loading verified bytes…'));
      preview.ontoggle = async () => {
        if (!preview.open || preview.dataset.loaded) return;
        preview.dataset.loaded = 'true';
        try {
          const blob = await options.artifact(path, 'text/plain');
          preview.lastElementChild.replaceWith(node('pre', await blob.text()));
        } catch (_) {
          preview.lastElementChild.textContent = 'Code preview unavailable.';
        }
      };
      panel.append(preview, button('Download ' + (kind === 'source' ? 'source' : 'replay script'), async () => {
        try { downloadStudioBlob(await options.artifact(path, 'text/plain'), filename); }
        catch (error) { options.message?.(error.message || 'Code download unavailable.', true); }
      }));
    }
  }

  function evidence(host, data, options) {
    const local = asList(options.thesis?.packages).filter(row => row.status === 'stale');
    const packages = data.packages.length || local.length
      ? section(host, data.packages.length ? 'Verified Research Packages' : 'Research packages') : null;
    for (const pkg of data.packages) {
      if (digest(pkg.root_sha256)) packages.append(digestButton(sentenceCase(pkg.outcome || 'Package'),
        pkg.root_sha256, {package_sha256: pkg.root_sha256, step_id: 'Research package', delivery_status: 'verified', clinical_release_allowed: false}));
      if (pkg.download_path) packages.append(button('Download .zip', () => options.download?.(pkg.download_path)));
      if (pkg.methods_md) {
        const completedPlans = asList(data.controlPlaneData?.plans).filter(p => p.status === 'completed');
        const methodChildren = [];
        if (completedPlans.length) {
          methodChildren.push(tableView(
            ['Analysis step', 'Method', 'Inputs', 'Language'],
            completedPlans.map(p => [
              p.objective || operationLabel(p.operation),
              operationLabel(p.operation),
              asList(p.inputs).map(i => i.name || i.port || i.role).filter(Boolean).join(', ') || '—',
              sentenceCase(p.exploratory_code?.language || 'python'),
            ]),
            'Recorded methods',
          ));
        }
        methodChildren.push(disclosure('Replay CLI & raw methods.md', markdown(pkg.methods_md)));
        packages.append(disclosure('Recorded methods & runtime', ...methodChildren));
      }
    }
    if (local.length) root.WorkbenchThesisStudio?.packageTable(packages, local, options.thesis.session_id, {download: options.download, message: options.message});
    const receipts = [];
    const emitted = new Set();
    const appendReceipt = (ref, step, run) => {
      const checksum = ref?.receipt_sha256 || ref?.event_sha256 || ref?.sha256;
      if (!digest(checksum) || emitted.has(checksum)) return;
      emitted.add(checksum);
      const labelText = step === 'tier2_exploratory_code' ? operationLabel(step) : sentenceCase(step || run?.operation || 'Receipt');
      receipts.push(digestButton(labelText, checksum,
        {...ref, receipt_sha256: checksum, step_id: step, delivery_status: 'verified', clinical_release_allowed: false}));
    };
    for (const run of data.completed) {
      appendReceipt(run.graph_execution, run.graph_execution?.step_id, run);
      if (digest(run.receipt_sha256)) appendReceipt({receipt_sha256: run.receipt_sha256}, run.operation, run);
      for (const [step, ref] of Object.entries(run.tool_receipts || {})) appendReceipt(ref, ref?.step || ref?.tool || step, run);
      if (digest(run.replay_bundle_sha256)) appendReceipt({receipt_sha256: run.replay_bundle_sha256}, 'Replay bundle', run);
    }
    for (const ref of asList(options.localReceipts)) appendReceipt(ref, ref.step_id);
    if (receipts.length) section(host, 'Tool execution receipts').append(...receipts);
    const verifiedOutputRows = [];
    for (const run of data.completed) {
      for (const [port, ref] of Object.entries(run.outputs || {})) {
        if (!digest(ref?.sha256)) continue;
        verifiedOutputRows.push([
          scientificTermLabel(port),
          ref.format ? String(ref.format).toUpperCase() : scientificTermLabel(ref.kind || 'Artifact'),
          run.run_id ? run.run_id.slice(0, 8) : operationLabel(run.operation),
          digestButton('SHA-256', ref.sha256, {
            artifact_sha256: ref.sha256, step_id: run.operation, representation: ref.representation_class || ref.kind,
            delivery_status: 'verified', clinical_release_allowed: false,
          }),
        ]);
      }
    }
    if (verifiedOutputRows.length) {
      host.append(disclosure(`Verified output artifacts (${verifiedOutputRows.length})`,
        interactiveTableView(['Output', 'Format', 'Run', 'Verification'], verifiedOutputRows, 'Verified output artifacts')));
    }
    const provenance = [];
    if (data.plugin.mounted_image_id)
      provenance.push(node('p', 'Pinned OCI image'), node('code', data.plugin.mounted_image_id));
    for (const pkg of data.packages) {
      const source = pkg.provenance_summary || {};
      const origInputs = asList(source.original_inputs);
      if (origInputs.length) {
        provenance.push(node('h4', 'Original inputs'), tableView(
          ['Input', 'Type', 'Access', 'SHA-256'],
          origInputs.map(item => [
            item.name || item.version_id || item.artifact_id || 'Input',
            scientificTermLabel(item.file_kind || item.representation_class || ''),
            sentenceCase(item.classification || 'public'),
            digest(item.sha256)
              ? digestButton('SHA-256', item.sha256, {
                artifact_sha256: item.sha256, step_id: 'Input', representation: item.file_kind || item.representation_class,
                delivery_status: 'verified', clinical_release_allowed: false,
              })
              : '—',
          ]),
          'Original inputs',
        ));
      }
      const derived = asList(source.derived_artifacts);
      if (derived.length) {
        provenance.push(node('h4', 'Packaged artifacts'), tableView(
          ['File path'],
          derived.map(name => [String(name)]),
          'Packaged artifacts',
        ));
      }
      provenance.push(disclosure('Raw provenance JSON',
        node('pre', JSON.stringify({original_inputs: origInputs, derived_artifacts: derived}, null, 2))));
    }
    if (provenance.length) host.append(disclosure('Provenance manifest', ...provenance));
    if (!host.children.length) {
      section(host, 'Evidence').append(node('p', 'No verified receipts or research packages are available.'));
    } else if (typeof host.prepend === 'function') {
      const intro = node('p',
        'Every input file, script, table, and figure is fingerprinted with a SHA-256 digest so you can verify exact file bytes and reproduce results without tampering.');
      intro.className = 'field-note';
      host.prepend(intro);
    }
    showApprovalPolicy(host, data.controlPlaneData);
    const limitations = Array.from(new Set(data.completed.flatMap(run => asList(run.limitations))), note => node('p', note));
    host.append(disclosure('Research limits', node('p', 'Clinical release is disabled pending independent scientific review and clinical validation.'),
      ...limitations));
  }

  function renderSession(host, tab, view, options) {
    const views = {overview, findings, figures, code: codeView, evidence};
    const key = view && `${view.session_id}:${tab}`;
    const animate = metricView.get(host) !== key;
    metricView.set(host, key);
    const mounted = motorGallery.get(host);
    if (mounted) {
      mounted.abort.abort();
      for (const url of mounted.urls) root.URL.revokeObjectURL(url);
      motorGallery.delete(host);
    }
    host.replaceChildren();
    host.hidden = !view || !views[tab];
    if (host.hidden) return;
    if (view.shared_motor_umap && ['overview', 'findings', 'figures'].includes(tab)) {
      localAnalysis(host, tab, view, options);
      if (tab === 'figures') retainedFigureCards(host, view, options);
      motorUmapSession(host, tab, view, options);
      if (tab === 'findings') findingTables(host, runTables(privatePlans(view).filter(verifiedPrivateRun)));
      return;
    }
    if (view.shared_motor_umap && ['code', 'evidence'].includes(tab)) {
      motorDocuments(host, tab, view, options);
      return;
    }
    if (typeof view.retained_comparison?.title === 'string' && ['overview', 'findings', 'figures'].includes(tab)) {
      retainedComparison(host, tab, view, options);
      if (tab === 'findings') findingTables(host, runTables(privatePlans(view).filter(verifiedPrivateRun)));
      return;
    }
    const data = sessionData(view, options);
    if (tab === 'overview') overview(host, data, options, animate);
    else if (tab === 'code') codeView(host, data, options);
    else if (tab === 'evidence') evidence(host, data, options);
    else if (tab === 'findings') findings(host, data, options);
    else views[tab](host, data, options);
  }

  root.WorkbenchStudio = {
    sessionLink,
    handoffView,
    mountDrawer,
    mountTabIndicator,
    revealCanvas,
    inspectReceipt: record => drawerController?.inspect(record),
    closeReceipt: () => drawerController?.close(false),
    setContext: controller => { contextController = controller; },
    get addContext() { return contextController ? addContext : undefined; },
    motorWorkflow,
    privateWorkflow,
    controlPlaneWorkflow,
    pluginWorkflow,
    renderSession,
    renderSessionRail,
  };
})(window);
