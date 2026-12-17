const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.resolve(__dirname, '../src/features/ai-agent/agent-artifact-text.ts'), 'utf8');
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const exported = {};
vm.runInNewContext(compiled, { exports: exported });
for (const failed of ['needs review', 'not passed']) {
  const text = `Saved draft.\n\n### Customers: compiled SQL\nCompile passed; sample preview ${failed}.\n\`\`\`sql\nSELECT ID FROM DB.S.CUSTOMERS\n\`\`\``;
  const result = exported.separateSqlPreview(text);
  assert.equal(result.artifacts.length, 1);
  assert.equal(result.artifacts[0].sql, 'SELECT ID FROM DB.S.CUSTOMERS');
  assert.equal(result.artifacts[0].compileValid, true);
  assert.equal(result.artifacts[0].previewValid, false);
  assert.equal(result.message.includes('review workspace'), false);
}
assert.equal(exported.TARGET_STATUS_LABELS.ready, 'Draft generated');
assert.equal(exported.TARGET_STATUS_LABELS.needs_review, 'Draft generated');
assert.equal(exported.TARGET_STATUS_LABELS.compile_failed, 'Compile failed');
assert.equal(exported.TARGET_STATUS_LABELS.preview_failed, 'Preview failed');
console.log('Draft results preserve generated SQL, failed checks, and legacy transcript hydration without routine review prompts.');

const test = require('node:test');
const panePath = path.resolve(__dirname, '../src/features/ai-agent/agent-artifact-pane.tsx');
const paneSource = fs.readFileSync(panePath, 'utf8');
const paneTree = ts.createSourceFile(panePath, paneSource, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const declarations = paneTree.statements.filter(node => ts.isFunctionDeclaration(node)
  && ['AgentArtifactPane', 'resultCells'].includes(node.name?.text));

// Match the existing UI harness: execute the component with deterministic hooks
// and inspect JSX/handlers without mounting a client or contacting the backend.
function workspace(overrides = {}) {
  const slots = [];
  let cursor = 0;
  let effects = [];
  const jsx = (type, props) => ({ type, props });
  const context = {
    exports: {},
    require: () => ({ jsx, jsxs: jsx, Fragment: 'Fragment' }),
    useId: () => 'workspace-test',
    useState: initial => {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [slots[index], next => { slots[index] = typeof next === 'function' ? next(slots[index]) : next; }];
    },
    useEffect: (effect, deps) => {
      const index = cursor++;
      if (!(index in slots) || deps.some((value, dependency) => !Object.is(value, slots[index][dependency]))) {
        slots[index] = deps;
        effects.push(effect);
      }
    },
    useMemo: callback => callback(),
    useRef: () => ({ current: null }),
    window: { innerWidth: 1200, localStorage: { getItem: () => null } },
    DEFAULT_PANE_WIDTH: 620, PANE_WIDTH_KEY: 'width', clampPaneWidth: value => value,
    TARGET_STATUS_LABELS: exported.TARGET_STATUS_LABELS,
  };
  for (const name of ['AiaBox', 'AiaButton', 'AiaIconButton', 'AiaInput', 'AiaSelect', 'AiaStack', 'AiaText',
    'Tab', 'Tabs', 'SqlHighlight', 'CloseFullscreenIcon', 'OpenInFullIcon', 'WrapTextIcon', 'ContentCopyIcon', 'CloseIcon']) context[name] = name;
  vm.runInNewContext(ts.transpileModule(declarations.map(node => node.getText(paneTree)).join('\n'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, context);
  const calls = [];
  const props = { pageMode: true, tab: 'results', plan: { status: 'ready' }, planContent: 'Plan details',
    hasResearch: true, researchText: 'Research details', researchContent: 'Research details',
    sqlArtifact: null, sqlActionDisabled: false, reviewIssueCount: 1, reviewContent: 'Review issue details',
    onSqlRevision: (...args) => calls.push(['revision', ...args]), onSqlReject: (...args) => calls.push(['reject', ...args]),
    ...overrides };
  let tree;
  function render(changes = {}) {
    Object.assign(props, changes);
    do {
      cursor = 0;
      effects = [];
      tree = context.exports.AgentArtifactPane(props);
      effects.forEach(effect => effect());
    } while (effects.length);
    return tree;
  }
  function nodes() {
    const result = [];
    function visit(value) {
      if (!value || typeof value !== 'object') return;
      if (Array.isArray(value)) return value.forEach(visit);
      result.push(value);
      visit(value.props?.children);
    }
    visit(tree);
    return result;
  }
  const find = predicate => { const node = nodes().find(predicate); assert.ok(node, 'Expected workspace element'); return node; };
  const changeTab = value => { find(node => node.type === 'Tabs').props.onChange(null, value); render(); };
  const button = label => find(node => node.type === 'AiaButton' && node.props.children === label);
  const text = () => JSON.stringify(tree);
  render();
  return { render, nodes, find, changeTab, button, text, calls };
}
const artifact = (mappingName, overrides = {}) => ({ mappingName, sql: `SELECT '${mappingName}'`, compileValid: true,
  previewValid: true, previewRows: ['{"ID":1}'], previewColumns: ['ID'], previewRowCount: 1,
  mappedCount: 3, unresolvedCount: 1, status: 'ready', ...overrides });

test('results default to a mapping summary with coverage and no SQL actions or preview', () => {
  const ui = workspace({ sqlArtifacts: [artifact('Customers'), artifact('Orders')] });
  for (const label of ['Proposed mappings', 'Customers', 'Orders', '75% coverage']) assert.ok(ui.text().includes(label));
  assert.doesNotMatch(ui.text(), /Edit SQL|Reject SQL|Generated SQL|Sample results/);
  assert.equal(ui.find(node => node.type === 'Tabs').props.value, 'results');
  assert.deepEqual(ui.calls, []);
});

test('MUI tabs link unique tab and panel IDs and retain Plan and Research', () => {
  const ui = workspace();
  assert.equal(ui.find(node => node.type === 'Tabs').props.variant, 'scrollable');
  const tabs = ui.nodes().filter(node => node.type === 'Tab');
  assert.deepEqual(tabs.map(node => node.props.label), ['Mappings', 'SQL', 'Preview', 'Review', 'Plan', 'Research']);
  for (const tab of tabs) {
    ui.changeTab(tab.props.value);
    const panel = ui.find(node => node.props?.role === 'tabpanel' && !node.props.hidden);
    assert.equal(panel.props.id, tab.props['aria-controls']);
    assert.equal(panel.props['aria-labelledby'], tab.props.id);
    assert.equal(ui.nodes().filter(node => node.props?.role === 'tabpanel' && !node.props.hidden).length, 1);
  }
  assert.deepEqual(ui.calls, []);
});

test('mapping selector stays shared across tabs and SQL edits only submit explicitly', () => {
  const ui = workspace({ sqlArtifacts: [artifact('Customers'), artifact('Orders')] });
  ui.find(node => node.type === 'AiaSelect').props.onChange('1'); ui.render();
  for (const tab of ['sql', 'preview', 'review', 'results', 'sql']) {
    ui.changeTab(tab);
    assert.equal(ui.find(node => node.type === 'AiaSelect').props.value, '1');
  }
  ui.button('Edit SQL').props.onClick(); ui.render();
  ui.find(node => node.props?.['aria-label'] === 'Edit SQL preview').props.onChange({ target: { value: 'SELECT 2' } }); ui.render();
  ui.changeTab('preview'); ui.changeTab('sql');
  assert.equal(ui.find(node => node.props?.['aria-label'] === 'Edit SQL preview').props.value, 'SELECT 2');
  assert.deepEqual(ui.calls, []);
  ui.button('Request validation').props.onClick(); ui.render();
  assert.deepEqual(ui.calls, [['revision', 'SELECT 2', '', 'Orders']]);
  ui.button('Reject SQL').props.onClick(); ui.render();
  assert.equal(ui.button('Send rejection').props.disabled, true);
  ui.find(node => node.type === 'AiaInput').props.onChange('Wrong source'); ui.render();
  assert.equal(ui.calls.length, 1);
  ui.button('Send rejection').props.onClick();
  assert.deepEqual(ui.calls[1], ['reject', 'Wrong source', 'Orders']);
});

test('explicit sql, review, plan and research entry points select the corresponding panel', () => {
  for (const tab of ['sql', 'review', 'plan', 'research']) {
    const ui = workspace({ tab, sqlArtifact: artifact('Customers') });
    assert.equal(ui.find(node => node.type === 'Tabs').props.value, tab);
    ui.render({ tab: 'results' });
    assert.equal(ui.find(node => node.type === 'Tabs').props.value, 'results');
    assert.deepEqual(ui.calls, []);
  }
});

test('missing SQL, blocked preview, empty preview and empty review have explanatory states', () => {
  const ui = workspace({ sqlArtifacts: [], reviewIssueCount: 0, reviewContent: null });
  assert.match(ui.text(), /No mapping results/);
  ui.changeTab('sql'); assert.match(ui.text(), /No SQL is available/);
  ui.changeTab('review'); assert.match(ui.text(), /No open review issues/);
  ui.render({ sqlArtifact: artifact('Blocked', { sql: '', status: 'blocked', reason: 'Missing source', previewRows: [], previewValid: false }) });
  ui.changeTab('sql'); assert.match(ui.text(), /Missing source/); assert.doesNotMatch(ui.text(), /Edit SQL/);
  ui.changeTab('preview'); assert.match(ui.text(), /No sample preview|Missing source/);
  ui.render({ sqlArtifact: artifact('Failed', { compileValid: false, previewValid: false, previewRows: [] }) });
  assert.match(ui.text(), /Preview is blocked until SQL compiles/);
  ui.render({ sqlArtifact: artifact('Empty', { previewRows: [], previewRowCount: 0 }) });
  assert.match(ui.text(), /Preview returned no rows/);
  ui.render({ sqlArtifact: artifact('Retained', { previewValid: false }) });
  assert.match(ui.text(), /retained sample rows, not a validated result/);
  assert.equal(ui.find(node => node.props?.['aria-label'] === 'Sample results').props.sx.overflow, 'auto');
  assert.deepEqual(ui.calls, []);
});

test('local tab choices notify the parent so existing artifact buttons can reopen SQL', () => {
  let selected;
  const ui = workspace({ tab: 'sql', onTabChange: value => { selected = value; }, sqlArtifact: artifact('Customers') });
  ui.changeTab('preview');
  assert.equal(selected, 'preview');
  ui.render({ tab: selected });
  ui.render({ tab: 'sql' });
  assert.equal(ui.find(node => node.type === 'Tabs').props.value, 'sql');
  assert.deepEqual(ui.calls, []);
});

test('summary selection and legacy samples remain usable without reported coverage', () => {
  const ui = workspace({ sqlArtifacts: [artifact('Customers'), artifact('Legacy', {
    mappedCount: 0, unresolvedCount: 0, previewColumns: [], previewRows: ["values={'NAME': 'Example', 'ID': 2}"],
  })] });
  assert.match(ui.text(), /Coverage not reported/);
  const summaries = ui.nodes().filter(node => node.type === 'AiaButton' && node.props['aria-pressed'] !== undefined);
  summaries[1].props.onClick(); ui.render(); ui.changeTab('preview');
  assert.equal(ui.find(node => node.type === 'AiaSelect').props.value, '1');
  assert.match(ui.text(), /Example/);
  assert.deepEqual(ui.calls, []);
});

test('changing mapping clears feedback and preserves disabled submission guard', () => {
  const ui = workspace({ tab: 'sql', sqlArtifacts: [artifact('Customers'), artifact('Orders')], sqlActionDisabled: true,
    sqlActionBlockReason: 'Wait for the current run.' });
  ui.button('Edit SQL').props.onClick(); ui.render();
  ui.find(node => node.type === 'AiaInput').props.onChange('Check source'); ui.render();
  assert.equal(ui.button('Request validation').props.disabled, true);
  assert.match(ui.text(), /Wait for the current run/);
  ui.find(node => node.type === 'AiaSelect').props.onChange('1'); ui.render();
  ui.button('Edit SQL').props.onClick(); ui.render();
  assert.equal(ui.find(node => node.props?.['aria-label'] === 'Edit SQL preview').props.value, "SELECT 'Orders'");
  assert.equal(ui.find(node => node.type === 'AiaInput').props.value, '');
  assert.deepEqual(ui.calls, []);
});
