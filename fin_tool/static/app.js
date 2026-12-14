/* fin_tool page behaviour: charts, inline categorisation, bulk edit, review queue, rule tester. */
(function () {
  'use strict';

  async function postJSON(url, body) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) throw new Error(data.error || 'Request failed (' + res.status + ')');
    return data;
  }

  function toast(message, actions, ms) {
    const box = document.getElementById('toasts');
    if (!box) return;
    const t = document.createElement('div');
    t.className = 'toast';
    const msg = document.createElement('div');
    msg.textContent = message;
    t.appendChild(msg);
    if (actions && actions.length) {
      const row = document.createElement('div');
      row.className = 'actions';
      actions.forEach((a) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = a.label;
        b.addEventListener('click', () => { t.remove(); a.onClick(); });
        row.appendChild(b);
      });
      t.appendChild(row);
    }
    box.appendChild(t);
    setTimeout(() => t.remove(), ms || (actions && actions.length ? 12000 : 5000));
  }

  const SOURCE_LABEL = { manual: 'You', rule: 'Rule', learned: 'Learned' };
  const SOURCE_TITLE = {
    manual: 'You chose this category',
    rule: 'Set by a categorisation rule',
    learned: 'Learned from how you categorised this merchant before',
  };
  function setSourcePill(cell, source) {
    let pill = cell.querySelector('.pill');
    if (!source) { if (pill) pill.remove(); return; }
    if (!pill) { pill = document.createElement('span'); cell.appendChild(pill); }
    pill.className = 'pill ' + source;
    pill.textContent = SOURCE_LABEL[source];
    pill.title = SOURCE_TITLE[source];
  }

  function createRule(pattern, categoryId) {
    return postJSON('/api/rules', {
      pattern, match_type: 'contains', field: 'description', direction: 'any',
      category_id: String(categoryId), priority: '100',
    }).then((r) => {
      toast('Rule created. ' + r.changed + ' transaction' + (r.changed === 1 ? '' : 's') + ' re-categorised.',
        r.changed ? [{ label: 'Reload', onClick: () => location.reload() }] : []);
    }).catch((e) => toast(e.message));
  }

  /* --- charts --- */
  function initCharts() {
    document.querySelectorAll('[data-chart]').forEach((el) => {
      const src = document.getElementById(el.dataset.source);
      if (!src || !window.FinCharts) return;
      try {
        window.FinCharts[el.dataset.chart](el, JSON.parse(src.textContent));
      } catch (e) {
        console.error('chart failed', e);
      }
    });
  }

  /* --- filters --- */
  function initFilters() {
    document.querySelectorAll('[data-autosubmit]').forEach((el) => {
      el.addEventListener('change', () => el.form.submit());
    });
    document.querySelectorAll('select[data-span]').forEach((span) => {
      const custom = span.form.querySelector('.custom-range');
      const sync = () => { if (custom) custom.hidden = span.value !== 'custom'; };
      span.addEventListener('change', () => { sync(); if (span.value !== 'custom') span.form.submit(); });
      sync();
    });
    document.querySelectorAll('select[data-new-account]').forEach((sel) => {
      const box = document.querySelector(sel.dataset.newAccount);
      const sync = () => { if (box) box.hidden = sel.value !== 'new'; };
      sel.addEventListener('change', sync);
      sync();
    });
  }

  /* --- two-step confirm for destructive buttons (no browser dialogs) --- */
  function initConfirm() {
    document.querySelectorAll('button[data-confirm]').forEach((btn) => {
      const original = btn.textContent;
      btn.addEventListener('click', (ev) => {
        if (btn.classList.contains('armed')) return;
        ev.preventDefault();
        btn.classList.add('armed');
        btn.textContent = btn.dataset.confirm;
        setTimeout(() => { btn.classList.remove('armed'); btn.textContent = original; }, 4000);
      });
    });
  }

  /* --- transactions table --- */
  function initTransactions() {
    const table = document.querySelector('table.txns');
    if (!table) return;
    table.addEventListener('change', async (ev) => {
      const sel = ev.target.closest('select.cat-select');
      if (!sel) return;
      const tr = sel.closest('tr');
      sel.disabled = true;
      try {
        const r = await postJSON('/api/transactions/' + sel.dataset.id, { category_id: sel.value || null });
        // sync every row on the page from the same merchant
        (r.merchant_rows || []).forEach((m) => {
          const row = table.querySelector('tr[data-id="' + m.id + '"]');
          if (!row) return;
          const s = row.querySelector('select.cat-select');
          s.value = m.category_id == null ? '' : String(m.category_id);
          setSourcePill(s.parentElement, m.source);
        });
        setSourcePill(sel.parentElement, r.source);
        const name = r.category_name || 'automatic';
        let msg = '“' + r.merchant + '” set to ' + name + '.';
        if (r.propagated) msg += ' ' + r.propagated + ' other transaction' + (r.propagated === 1 ? '' : 's') + ' from this merchant also updated.';
        const actions = [];
        if (r.category_id && !r.rule_exists) {
          actions.push({ label: 'Always: “' + r.merchant + '” → ' + r.category_name, onClick: () => createRule(r.merchant, r.category_id) });
        }
        toast(msg, actions);
      } catch (e) {
        toast(e.message);
      } finally {
        sel.disabled = false;
      }
      tr.classList.remove('uncat');
    });

    // bulk selection
    const bar = document.querySelector('.bulk-bar');
    const all = document.getElementById('check-all');
    const checks = () => Array.from(table.querySelectorAll('input.row-check'));
    const sync = () => {
      const n = checks().filter((c) => c.checked).length;
      if (bar) { bar.hidden = n === 0; bar.querySelector('.n').textContent = n; }
    };
    if (all) all.addEventListener('change', () => { checks().forEach((c) => { c.checked = all.checked; }); sync(); });
    table.addEventListener('click', (ev) => { if (ev.target.classList.contains('row-check')) sync(); });
    if (bar) {
      bar.querySelector('button.apply').addEventListener('click', async () => {
        const ids = checks().filter((c) => c.checked).map((c) => c.value);
        const cat = bar.querySelector('select').value;
        try {
          await postJSON('/api/transactions/bulk', { ids, category_id: cat || null });
          location.reload();
        } catch (e) { toast(e.message); }
      });
    }
  }

  /* --- review queue --- */
  function initReview() {
    const rows = () => Array.from(document.querySelectorAll('.review-row'));

    // Save one merchant row. Returns true if the page is about to reload.
    async function saveRow(row) {
      const btn = row.querySelector('button.save');
      const cat = row.querySelector('select').value;
      if (!cat) { toast('Pick a category first.'); return false; }
      const ruleBox = row.querySelector('input[type=checkbox]');
      btn.disabled = true;
      try {
        const r = await postJSON('/api/review', {
          merchant_key: row.dataset.key,
          category_id: cat,
          create_rule: ruleBox.checked,
          pattern: row.querySelector('input.pattern').value,
        });
        if (r.rule_id) { location.reload(); return true; }
        row.remove();
        const counter = document.getElementById('remaining');
        if (counter) counter.textContent = r.remaining;
        const badge = document.querySelector('.topbar .badge');
        if (badge) { if (r.remaining) badge.textContent = r.remaining; else badge.remove(); }
        if (!document.querySelector('.review-row')) { location.reload(); return true; }
        return false;
      } catch (e) {
        btn.disabled = false;
        throw e;
      }
    }

    rows().forEach((row) => {
      row.querySelector('button.save').addEventListener('click', () => {
        saveRow(row).then(updateSaveAll).catch((e) => toast(e.message));
      });
      // Changing the category by hand means it's no longer the AI's pick.
      row.querySelector('select').addEventListener('change', () => {
        if (row.dataset.aiCategory && row.querySelector('select').value !== row.dataset.aiCategory) {
          row.classList.remove('ai-suggested');
          updateSaveAll();
        }
      });
    });

    const suggestBtn = document.getElementById('ai-suggest');
    const saveAllBtn = document.getElementById('ai-save-all');

    function updateSaveAll() {
      if (!saveAllBtn) return;
      const n = document.querySelectorAll('.review-row.ai-suggested').length;
      saveAllBtn.hidden = n === 0;
      saveAllBtn.textContent = 'Save ' + n + ' AI suggestion' + (n === 1 ? '' : 's');
    }

    if (suggestBtn) {
      suggestBtn.addEventListener('click', async () => {
        const label = suggestBtn.textContent;
        suggestBtn.disabled = true;
        suggestBtn.textContent = 'Asking ' + (suggestBtn.dataset.provider || 'AI') + '…';
        try {
          const r = await postJSON('/api/review/suggest', { merchant_keys: rows().map((row) => row.dataset.key) });
          const byKey = new Map(r.suggestions.map((s) => [s.merchant_key, s]));
          let placed = 0, unsure = 0;
          rows().forEach((row) => {
            const s = byKey.get(row.dataset.key);
            const note = row.querySelector('.ai-note');
            if (!s) return;
            note.hidden = false;
            note.className = 'ai-note small';
            if (s.category_id === null) {
              unsure += 1;
              note.textContent = 'AI unsure' + (s.reason ? ': ' + s.reason : '');
              note.classList.add('unsure');
              return;
            }
            placed += 1;
            const select = row.querySelector('select');
            select.value = String(s.category_id);
            row.dataset.aiCategory = String(s.category_id);
            row.classList.add('ai-suggested');
            note.textContent = 'AI · ' + s.confidence + ' confidence' + (s.reason ? ' · ' + s.reason : '');
            note.classList.add('conf-' + s.confidence);
          });
          updateSaveAll();
          let msg = (suggestBtn.dataset.provider || 'AI') + ' suggested categories for ' + placed + ' merchant' + (placed === 1 ? '' : 's');
          if (unsure) msg += ' (' + unsure + ' unsure)';
          if (r.total > r.asked) msg += '. Only the first ' + r.asked + ' were sent; run it again after saving.';
          toast(msg + '. Check them, then save.');
        } catch (e) {
          toast(e.message);
        } finally {
          suggestBtn.disabled = false;
          suggestBtn.textContent = label;
        }
      });
    }

    if (saveAllBtn) {
      saveAllBtn.addEventListener('click', async () => {
        saveAllBtn.disabled = true;
        let saved = 0;
        try {
          for (const row of Array.from(document.querySelectorAll('.review-row.ai-suggested'))) {
            if (!row.isConnected) continue;
            const reloading = await saveRow(row);
            saved += 1;
            if (reloading) return;
          }
          toast('Saved ' + saved + ' suggestion' + (saved === 1 ? '' : 's') + '.');
        } catch (e) {
          toast(e.message);
        } finally {
          saveAllBtn.disabled = false;
          updateSaveAll();
        }
      });
    }
  }

  /* --- live rule tester --- */
  function initRuleTester() {
    document.querySelectorAll('form[data-rule-test]').forEach((form) => {
      const out = form.querySelector('.rule-test');
      let t = null;
      const run = async () => {
        const fd = new FormData(form);
        if (!fd.get('pattern')) { out.replaceChildren(); return; }
        const params = new URLSearchParams();
        ['pattern', 'match_type', 'field', 'direction'].forEach((k) => params.set(k, fd.get(k) || ''));
        const res = await fetch('/api/rules/test?' + params).then((r) => r.json()).catch(() => null);
        out.replaceChildren();
        if (!res) return;
        const p = document.createElement('p');
        if (!res.ok) { p.className = 'neg-text'; p.textContent = res.error; out.appendChild(p); return; }
        p.textContent = 'Matches ' + res.count + ' existing transaction' + (res.count === 1 ? '' : 's') +
          (res.manual ? ' (' + res.manual + ' you categorised manually will not change)' : '') + '.';
        out.appendChild(p);
        if (res.samples.length) {
          const ul = document.createElement('ul');
          ul.className = 'small muted';
          res.samples.forEach((s) => {
            const li = document.createElement('li');
            li.textContent = s.date + ' · ' + s.merchant + ' · ' + window.FinCharts.money(s.amount) + ' · currently ' + s.category;
            ul.appendChild(li);
          });
          out.appendChild(ul);
        }
      };
      form.addEventListener('input', () => { clearTimeout(t); t = setTimeout(run, 300); });
      form.addEventListener('change', () => { clearTimeout(t); t = setTimeout(run, 100); });
    });
  }

  /* --- budgets: "use suggestion" buttons and live monthly equivalent --- */
  function initBudgets() {
    document.querySelectorAll('button[data-use-suggestion]').forEach((b) => {
      b.addEventListener('click', () => {
        const row = b.closest('tr');
        row.querySelector('input[type=number]').value = b.dataset.useSuggestion;
        row.querySelector('select').value = 'month';
      });
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    initCharts();
    initFilters();
    initConfirm();
    initTransactions();
    initReview();
    initRuleTester();
    initBudgets();
  });
})();
