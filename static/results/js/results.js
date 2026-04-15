(() => {
  // ------- utils -------
  const $  = (sel, ctx=document) => ctx.querySelector(sel);
  const $$ = (sel, ctx=document) => Array.from(ctx.querySelectorAll(sel));
  const on = (el, ev, cb) => el && el.addEventListener(ev, cb);
  const debounce = (fn, ms=250) => {
    let t; return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
  };

  // CSRF (Django)
  function getCookie(name) {
    const v = document.cookie.match('(^|;)\\s*' + name + '\\s*=\\s*([^;]+)');
    return v ? v.pop() : '';
  }
  const CSRF = getCookie('csrftoken');

  // ------- toast -------
  function toast(msg, dur=1800){
    let el = $('.rs-toast');
    if(!el){
      el = document.createElement('div');
      el.className = 'rs-toast';
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.classList.add('rs-toast--show');
    setTimeout(() => el.classList.remove('rs-toast--show'), dur);
  }

  // ------- filters -------
  // rows must carry data attributes matching filter keys.
  // e.g. <tr data-session="3" data-term="1" data-exam="2" ...>
  function initFilters({rowSelector, filterSelectors}) {
    const rows = $$(rowSelector);
    const filters = filterSelectors.map(sel => $(sel)).filter(Boolean);
    const apply = () => {
      const values = Object.fromEntries(filters.map(f => [f.id, f.value || '']));
      let visible = 0;
      rows.forEach(r => {
        const show = filters.every(f => {
          const key = f.dataset.key || f.id.replace(/^f-/, ''); // supports data-key or id convention
          const v   = f.value || '';
          return !v || r.dataset[key] === v;
        });
        r.style.display = show ? '' : 'none';
        if(show) visible++;
      });
      const noneId = 'rs-no-filter-msg';
      let none = $('#' + noneId);
      if(!visible){
        if(!none){
          none = document.createElement('tr');
          none.id = noneId;
          none.innerHTML = `<td colspan="99" style="padding:20px;text-align:center;font-weight:700;">No results present in the current filtering.</td>`;
          rows[0] && rows[0].parentElement.appendChild(none);
        }
      }else{
        none && none.remove();
      }
    };
    filters.forEach(f => on(f, 'change', apply));
    apply();
  }

  // ------- CSV export -------
  function exportTableToCSV(tableSel, filename='export.csv') {
    const table = $(tableSel);
    if(!table) return;
    const rows = $$('tr', table);
    const data = rows.map(tr =>
      $$(tr.children).map(td => {
        const txt = (td.innerText || '').replace(/\s+/g,' ').trim().replaceAll('"','""');
        return `"${txt}"`;
      }).join(',')
    ).join('\n');

    const blob = new Blob([data], {type: 'text/csv;charset=utf-8;'});
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = filename; a.click();
    URL.revokeObjectURL(url);
  }

  // ------- score grid -------
  // Expects:
  // - inputs: [data-score] with optional data-max (default 100), data-type="test|exam"
  // - per-row outputs: elements with [data-avg], [data-total], [data-grade]
  // - optional overall footer: [data-overall-avg], [data-overall-total]
  // - optional dataset weights on container: data-test-weight, data-exam-weight (summing to 100)
  function initScoreGrid(containerSel, {
    clampMin=0, defaultMax=100, passMark=25,
    onRowChange=null, onGridChange=null, gradeScale=null
  } = {}) {
    const wrap = $(containerSel);
    if(!wrap) return;

    const testWeight = Number(wrap.dataset.testWeight || 50); // %
    const examWeight = Number(wrap.dataset.examWeight || 50); // %

    const rows = $$('[data-row]', wrap);

    function computeGrade(avg){
      if (typeof gradeScale === 'function') return gradeScale(avg);
      if (avg >= 41) return 'A';
      if (avg >= 30) return 'B';
      if (avg >= 25) return 'C';
      if (avg >= 15) return 'D';
      return 'F';
    }

    function clamp(input){
      const max = Number(input.dataset.max || defaultMax);
      let v = Number(input.value);
      if (isNaN(v)) v = 0;
      if (v < clampMin) v = clampMin;
      if (v > max) v = max;
      input.value = String(v);
      return v;
    }

    function updateRow(row){
      const scores = $$('[data-score]', row);
      let testScore = 0, examScore = 0;
      scores.forEach(inp => {
        const v = clamp(inp);
        inp.classList.toggle('invalid', isNaN(v));
        if ((inp.dataset.type || '').toLowerCase() === 'exam') examScore += v;
        else testScore += v;
      });

      // Weighted average out of 50? or out of 100 then halve? We’ll compute normalized 0–100 first.
      const weighted = (testScore * (testWeight/100)) + (examScore * (examWeight/100));
      const total = testScore + examScore;
      const avgEl   = $('[data-avg]', row);
      const totEl   = $('[data-total]', row);
      const gradeEl = $('[data-grade]', row);

      avgEl && (avgEl.textContent = (Math.round(weighted*100)/100).toFixed(2));
      totEl && (totEl.textContent = total.toFixed(2));
      gradeEl && (gradeEl.textContent = computeGrade(weighted));

      const status = $('[data-status]', row);
      if(status){
        const ok = weighted >= passMark;
        status.textContent = ok ? 'PASS' : 'FAIL';
        status.className = 'rs-badge ' + (ok ? 'rs-badge--open' : 'rs-badge--closed');
      }

      if (typeof onRowChange === 'function') onRowChange(row);
    }

    function updateGrid(){
      rows.forEach(updateRow);
      // overall footer
      const avgs = rows.map(r => Number($('[data-avg]', r)?.textContent || 0)).filter(n=>!isNaN(n));
      const tots = rows.map(r => Number($('[data-total]', r)?.textContent || 0)).filter(n=>!isNaN(n));
      const overallAvg = avgs.length ? (avgs.reduce((a,b)=>a+b,0) / avgs.length) : 0;
      const overallTot = tots.length ? tots.reduce((a,b)=>a+b,0) : 0;

      const footAvg = $('[data-overall-avg]', wrap);
      const footTot = $('[data-overall-total]', wrap);
      footAvg && (footAvg.textContent = overallAvg.toFixed(2));
      footTot && (footTot.textContent = overallTot.toFixed(2));

      if (typeof onGridChange === 'function') onGridChange({overallAvg, overallTot});
    }

    // listeners
    $$(containerSel + ' [data-score]').forEach(inp => {
      on(inp, 'input', debounce(() => { updateRow(inp.closest('[data-row]')); updateGrid(); }, 120));
      on(inp, 'blur',  () => { updateRow(inp.closest('[data-row]')); updateGrid(); });
    });

    updateGrid();
  }

  // ------- autosave (optional) -------
  // Attach to a <form data-autosave-url="...">
  function initAutosave(formSel, {extraData=null, onSaved=null, onError=null} = {}) {
    const form = $(formSel);
    if(!form || !form.dataset.autosaveUrl) return;

    const save = debounce(async () => {
      const url = form.dataset.autosaveUrl;
      const fd = new FormData(form);
      if (typeof extraData === 'function') {
        const x = extraData(); Object.entries(x||{}).forEach(([k,v]) => fd.append(k, v));
      }
      try{
        const res = await fetch(url, { method:'POST', headers:{ 'X-CSRFToken': CSRF }, body: fd });
        if (!res.ok) throw new Error('Network');
        onSaved ? onSaved(await res.json()) : toast('Saved ✅');
      }catch(e){
        onError ? onError(e) : toast('Save failed ❌');
      }
    }, 400);

    // Save on any input change
    $$('input,select,textarea', form).forEach(el => on(el, 'input', save));
  }

  // ------- public API -------
  window.ResultsUI = {
    toast,
    initFilters,
    exportTableToCSV,
    initScoreGrid,
    initAutosave,
  };

  // ------- auto hooks (safe no-ops if not present) -------
  document.addEventListener('DOMContentLoaded', () => {
    // Example auto-wiring conventions (opt-in with data attributes):

    // Filters: table rows wrapper should be present + filter controls with ids
    const autoFilter = $('[data-rs-filters]');
    if (autoFilter) {
      const cfg = {
        rowSelector: autoFilter.dataset.rows || '#window-rows tr',
        filterSelectors: (autoFilter.dataset.controls || ' #f-session, #f-term, #f-exam, #f-class')
          .split(',')
          .map(s => s.trim())
      };
      initFilters(cfg);
    }

    // Score grid
    $$('[data-rs-score-grid]').forEach(grid => {
      const sel = `[data-rs-score-grid][data-grid="${grid.dataset.grid}"]`;
      initScoreGrid(sel, {});
    });

    // CSV export buttons: <button data-rs-export="#table-id" data-file="name.csv">
    $$('[data-rs-export]').forEach(btn => {
      on(btn, 'click', () => {
        exportTableToCSV(btn.dataset.rsExport, btn.dataset.file || 'export.csv');
      });
    });

    // Autosave
    $$('form[data-autosave-url]').forEach(f => initAutosave(`#${f.id || f.getAttribute('name') || 'autosave-form'}`));
  });
})();
