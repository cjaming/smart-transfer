/**
 * QA harness: history list scroll (AC-01..06 + layout isolation)
 * Usage: node docs/qa/scripts/history-list-scroll-qa.mjs
 * Requires: puppeteer-core + Google Chrome. No backend — injects mock history DOM.
 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import puppeteer from 'puppeteer-core';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '../../..');
const ARTIFACTS = path.join(ROOT, 'docs/qa/artifacts');
const CHROME =
  process.env.CHROME_PATH ||
  ['/usr/local/bin/google-chrome', '/usr/bin/google-chrome', '/usr/bin/chromium'].find((p) =>
    fs.existsSync(p)
  );

fs.mkdirSync(ARTIFACTS, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function mime(file) {
  if (file.endsWith('.html')) return 'text/html; charset=utf-8';
  if (file.endsWith('.js')) return 'application/javascript';
  if (file.endsWith('.css')) return 'text/css';
  if (file.endsWith('.svg')) return 'image/svg+xml';
  return 'application/octet-stream';
}

function startServer() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      const urlPath = decodeURIComponent((req.url || '/').split('?')[0]);
      let filePath = path.join(ROOT, urlPath === '/' ? 'translate.html' : urlPath);
      if (!filePath.startsWith(ROOT) || !fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
        res.writeHead(404);
        res.end('not found');
        return;
      }
      res.writeHead(200, { 'Content-Type': mime(filePath) });
      fs.createReadStream(filePath).pipe(res);
    });
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      resolve({ server, base: `http://127.0.0.1:${port}` });
    });
  });
}

/** Abort backend fetches so empty-state race does not overwrite injected DOM. */
async function blockBackendApis(page) {
  await page.setRequestInterception(true);
  page.on('request', (req) => {
    const u = req.url();
    if (/:5000\/api\//.test(u) || u.includes('/api/translate/')) {
      if (u.includes('/history')) {
        req.respond({
          status: 200,
          contentType: 'application/json',
          headers: { 'Access-Control-Allow-Origin': '*' },
          body: JSON.stringify({ items: [] }),
        });
        return;
      }
      req.respond({
        status: 200,
        contentType: 'application/json',
        headers: { 'Access-Control-Allow-Origin': '*' },
        body: JSON.stringify({ ok: true }),
      });
      return;
    }
    req.continue().catch(() => {});
  });
}

async function injectHistory(page, count) {
  await page.evaluate((n) => {
    const list = document.getElementById('historyList');
    const toolbar = document.getElementById('historyToolbar');
    if (!list) throw new Error('#historyList missing');
    if (n === 0) {
      list.innerHTML = `<div class="history-empty">${typeof t === 'function' ? t('historyEmpty') : '暂无记录'}</div>`;
      if (toolbar) toolbar.style.display = 'none';
      return;
    }
    if (toolbar) toolbar.style.display = 'flex';
    const selectAll = document.getElementById('historySelectAll');
    if (selectAll) selectAll.checked = false;
    list.innerHTML = Array.from({ length: n }, (_, i) => {
      const id = `job-${String(i + 1).padStart(3, '0')}`;
      const done = i % 5 !== 0;
      const badge = done
        ? '<span class="badge-status done">已完成</span>'
        : '<span class="badge-status error">失败</span>';
      const out = done
        ? `<a class="primary" href="#download-out-${id}">译文</a>`
        : '';
      const src = `<a href="#download-src-${id}">原文</a>`;
      const read = done
        ? `<button type="button" class="history-read-btn" data-job-id="${id}" data-file-name="doc-${i + 1}.pdf">在线阅读</button>`
        : '';
      const del = `<button type="button" class="history-del-btn" data-job-id="${id}">删除</button>`;
      return `<div class="history-item" data-job-id="${id}">
        <input type="checkbox" class="history-check" data-job-id="${id}" onchange="onHistoryCheckChange()">
        ${badge}
        <div class="history-meta">
          <div class="history-name" title="document-${i + 1}.pdf">document-${i + 1}-long-name-for-ellipsis.pdf</div>
          <div class="history-sub">2026-08-10 12:00 · ${(10 + i).toFixed(1)}s · ${50 + i} KB</div>
        </div>
        <div class="history-actions">${out}${src}${read}${del}</div>
      </div>`;
    }).join('');
    if (typeof updateHistoryDeleteBtn === 'function') updateHistoryDeleteBtn();
  }, count);
  // Prevent subsequent loadHistory() from wiping injection
  await page.evaluate(() => {
    window.loadHistory = async () => {};
  });
}

async function openFileTab(page) {
  await page.evaluate(() => {
    const btn =
      document.querySelector('.tab-btn[onclick*="file"]') || document.querySelectorAll('.tab-btn')[1];
    if (typeof switchTab === 'function') switchTab('file', btn);
  });
  await page.waitForSelector('#panel-file.active');
}

async function measure(page) {
  return page.evaluate(() => {
    const list = document.getElementById('historyList');
    const panel = document.getElementById('panel-file');
    const toolbar = document.getElementById('historyToolbar');
    const header = document.querySelector('#historyPanel .history-header');
    const items = [...document.querySelectorAll('#historyList .history-item')];
    const last = items[items.length - 1];
    const htmlOv = getComputedStyle(document.documentElement).overflow;
    const bodyOv = getComputedStyle(document.body).overflow;
    const listCs = getComputedStyle(list);
    const panelCs = getComputedStyle(panel);
    const toolbarRect = toolbar?.getBoundingClientRect();
    const headerRect = header?.getBoundingClientRect();
    const listRect = list.getBoundingClientRect();
    const lastRect = last?.getBoundingClientRect();
    const viewportH = window.innerHeight;
    const viewportW = window.innerWidth;
    const sticky = header ? getComputedStyle(header).position : null;

    return {
      viewport: { w: viewportW, h: viewportH },
      htmlOverflow: htmlOv,
      bodyOverflow: bodyOv,
      list: {
        scrollTop: list.scrollTop,
        scrollHeight: list.scrollHeight,
        clientHeight: list.clientHeight,
        overflowY: listCs.overflowY,
        canScroll: list.scrollHeight > list.clientHeight + 1,
        tabindex: list.getAttribute('tabindex'),
        rect: { top: listRect.top, bottom: listRect.bottom, height: listRect.height },
      },
      panel: {
        overflowY: panelCs.overflowY,
        scrollTop: panel.scrollTop,
        scrollHeight: panel.scrollHeight,
        clientHeight: panel.clientHeight,
        canScroll: panel.scrollHeight > panel.clientHeight + 1,
      },
      toolbar: {
        display: toolbar ? getComputedStyle(toolbar).display : null,
        rect: toolbarRect
          ? { top: toolbarRect.top, bottom: toolbarRect.bottom, height: toolbarRect.height }
          : null,
        inViewport:
          !!toolbarRect &&
          toolbarRect.height > 0 &&
          toolbarRect.bottom > 0 &&
          toolbarRect.top < viewportH,
      },
      header: headerRect
        ? {
            top: headerRect.top,
            bottom: headerRect.bottom,
            height: headerRect.height,
            position: sticky,
          }
        : null,
      itemCount: items.length,
      lastItem: last
        ? {
            id: last.dataset.jobId,
            fullyInListViewport:
              lastRect.top >= listRect.top - 2 && lastRect.bottom <= listRect.bottom + 2,
            atListScrollEnd:
              list.scrollTop >= list.scrollHeight - list.clientHeight - 2,
            bottomVisible: lastRect.bottom <= listRect.bottom + 3,
            rect: {
              top: lastRect.top,
              bottom: lastRect.bottom,
              height: lastRect.height,
            },
            tallerThanList: lastRect.height > listRect.height + 1,
          }
        : null,
      emptyVisible: !!document.querySelector('#historyList .history-empty'),
    };
  });
}

async function scrollListToBottom(page) {
  await page.evaluate(() => {
    const list = document.getElementById('historyList');
    list.scrollTop = list.scrollHeight;
  });
  await sleep(80);
}

async function wheelScroll(page, deltaY = 800) {
  const box = await page.$('#historyList');
  const rect = await box.boundingBox();
  if (!rect || rect.height < 5) return;
  await page.mouse.move(rect.x + rect.width / 2, rect.y + Math.min(40, rect.height / 2));
  await page.mouse.wheel({ deltaY });
  await sleep(100);
}

async function screenshot(page, name) {
  const file = path.join(ARTIFACTS, name);
  await page.screenshot({ path: file, fullPage: false });
  return file;
}

async function runCase(browser, name, viewport, itemCount, fn) {
  const page = await browser.newPage();
  await page.setViewport(viewport);
  await blockBackendApis(page);
  const result = { name, viewport, itemCount, status: 'Pass', notes: [], metrics: null, screenshots: [] };
  try {
    await fn(page, result);
  } catch (err) {
    result.status = 'Fail';
    result.notes.push(String(err && err.stack ? err.stack : err));
  }
  await page.close();
  return result;
}

async function gotoReady(page, base) {
  await page.goto(`${base}/translate.html`, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.waitForSelector('#historyList');
}

async function main() {
  if (!CHROME) {
    console.error('Chrome not found');
    process.exit(2);
  }
  const { server, base } = await startServer();
  const browser = await puppeteer.launch({
    executablePath: CHROME,
    headless: 'new',
    args: ['--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage'],
  });

  const report = {
    base,
    chrome: CHROME,
    startedAt: new Date().toISOString(),
    cases: [],
  };

  // AC-01
  report.cases.push(
    await runCase(browser, 'AC-01 long list scroll to bottom (desktop)', { width: 1280, height: 900 }, 20, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 20);
      await sleep(50);
      let m = await measure(page);
      result.metrics = { before: m };
      result.screenshots.push(await screenshot(page, 'ac01-before-scroll.png'));
      if (!(m.list.overflowY.includes('auto') || m.list.overflowY.includes('scroll'))) {
        result.status = 'Fail';
        result.notes.push(`expected overflow-y auto, got ${m.list.overflowY}`);
      }
      if (!m.list.canScroll) {
        result.status = 'Fail';
        result.notes.push(
          `list not scrollable: scrollHeight=${m.list.scrollHeight} clientHeight=${m.list.clientHeight}`
        );
      }
      if (m.htmlOverflow !== 'hidden' || m.bodyOverflow !== 'hidden') {
        result.status = 'Fail';
        result.notes.push(`page overflow changed: html=${m.htmlOverflow} body=${m.bodyOverflow}`);
      }
      if (m.list.tabindex !== '0') {
        result.status = 'Fail';
        result.notes.push('tabindex missing on #historyList');
      }
      const beforeTop = m.list.scrollTop;
      await wheelScroll(page, 2400);
      m = await measure(page);
      if (!(m.list.scrollTop > beforeTop) && m.list.canScroll) {
        // wheel may fail if list not hovered — still try programmatic
        result.notes.push('wheel did not move scrollTop; falling back to scrollTop=max');
      }
      await scrollListToBottom(page);
      m = await measure(page);
      result.metrics.after = m;
      result.screenshots.push(await screenshot(page, 'ac01-after-scroll.png'));
      if (!m.lastItem?.fullyInListViewport) {
        result.status = 'Fail';
        result.notes.push('last history item not fully visible in #historyList after scroll');
      }
      const clicked = await page.evaluate(() => {
        const last = [...document.querySelectorAll('#historyList .history-item')].at(-1);
        const cb = last?.querySelector('.history-check');
        if (!cb) return false;
        cb.click();
        return cb.checked;
      });
      if (!clicked) {
        result.status = 'Fail';
        result.notes.push('could not check last item checkbox');
      }
      result.notes.push(
        `scrollHeight=${m.list.scrollHeight} clientHeight=${m.list.clientHeight} scrollTop=${m.list.scrollTop}`
      );
    })
  );

  // AC-02
  report.cases.push(
    await runCase(browser, 'AC-02 toolbar outside scroll / still usable', { width: 1280, height: 900 }, 20, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 20);
      await scrollListToBottom(page);
      const m = await measure(page);
      result.metrics = m;
      result.screenshots.push(await screenshot(page, 'ac02-toolbar.png'));
      if (!m.toolbar.inViewport) {
        result.status = 'Fail';
        result.notes.push('toolbar not in viewport after list scrolled to bottom');
      }
      if (m.toolbar.rect && m.list.rect && m.toolbar.rect.top > m.list.rect.top + 1) {
        result.status = 'Fail';
        result.notes.push('toolbar appears below list top — may be inside scroll region');
      }
      const selectAllOk = await page.evaluate(() => {
        const btn = document.getElementById('historySelectAll');
        if (!btn) return false;
        btn.click();
        const boxes = [...document.querySelectorAll('#historyList .history-check')];
        return boxes.length > 0 && boxes.every((b) => b.checked);
      });
      if (!selectAllOk) {
        result.status = 'Fail';
        result.notes.push('select-all did not check all boxes while scrolled');
      } else {
        result.notes.push('select-all worked while list scrolled to bottom');
      }
      const delEnabled = await page.evaluate(() => {
        const b = document.getElementById('historyDeleteSelected');
        return b && !b.disabled;
      });
      if (!delEnabled) {
        result.status = 'Fail';
        result.notes.push('delete-selected disabled after select-all');
      }
    })
  );

  // AC-03 empty
  report.cases.push(
    await runCase(browser, 'AC-03 empty state', { width: 1280, height: 900 }, 0, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 0);
      const m = await measure(page);
      result.metrics = m;
      result.screenshots.push(await screenshot(page, 'ac03-empty.png'));
      if (!m.emptyVisible) {
        result.status = 'Fail';
        result.notes.push('empty state not visible');
      }
      if (m.list.canScroll) {
        result.status = 'Fail';
        result.notes.push('empty list should not be scrollable');
      }
      if (m.toolbar.display && m.toolbar.display !== 'none') {
        result.status = 'Fail';
        result.notes.push('toolbar should be hidden when empty');
      }
    })
  );

  // AC-03 short
  report.cases.push(
    await runCase(browser, 'AC-03 short list (2 items)', { width: 1280, height: 900 }, 2, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 2);
      const m = await measure(page);
      result.metrics = m;
      result.screenshots.push(await screenshot(page, 'ac03-short.png'));
      if (m.itemCount !== 2) {
        result.status = 'Fail';
        result.notes.push(`expected 2 items, got ${m.itemCount}`);
      }
      if (m.list.canScroll) {
        result.status = 'Fail';
        result.notes.push('short list unexpectedly scrollable');
      }
      result.notes.push(
        `clientHeight=${m.list.clientHeight} scrollHeight=${m.list.scrollHeight} (flex leftover height OK if not scrollable)`
      );
    })
  );

  // AC-04 UI path (backend Blocked)
  report.cases.push(
    await runCase(browser, 'AC-04 select/delete UI (API mocked/Blocked)', { width: 1280, height: 900 }, 12, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 12);
      await scrollListToBottom(page);
      let dialogSeen = false;
      page.once('dialog', async (d) => {
        dialogSeen = true;
        await d.dismiss();
      });
      await page.evaluate(() => {
        const last = [...document.querySelectorAll('#historyList .history-item')].at(-1);
        last.querySelector('.history-del-btn')?.click();
      });
      await sleep(200);
      if (!dialogSeen) {
        result.status = 'Fail';
        result.notes.push('delete confirm dialog not shown');
      } else {
        result.notes.push('delete confirm dialog shown; real API persistence Blocked (no backend)');
      }
      result.backend = 'Blocked';
      result.metrics = await measure(page);
      result.screenshots.push(await screenshot(page, 'ac04-delete-dialog-path.png'));
    })
  );

  // AC-05
  report.cases.push(
    await runCase(browser, 'AC-05 download/reader buttons (backend Blocked)', { width: 1280, height: 900 }, 15, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 15);
      await scrollListToBottom(page);
      const info = await page.evaluate(() => {
        const items = [...document.querySelectorAll('#historyList .history-item')];
        const done = items.filter((it) => it.querySelector('a.primary')).at(-1);
        if (!done) return null;
        done.scrollIntoView({ block: 'nearest' });
        return {
          hasOut: !!done.querySelector('a.primary'),
          hasSrc: !!done.querySelector('a[href*="download-src"]'),
          hasRead: !!done.querySelector('.history-read-btn'),
          hasDel: !!done.querySelector('.history-del-btn'),
          inList: (() => {
            const lr = document.getElementById('historyList').getBoundingClientRect();
            const r = done.getBoundingClientRect();
            return r.top >= lr.top - 2 && r.bottom <= lr.bottom + 2;
          })(),
        };
      });
      result.metrics = info;
      result.backend = 'Blocked';
      if (!info?.hasOut || !info?.hasRead || !info?.hasDel) {
        result.status = 'Fail';
        result.notes.push('action buttons missing on done items');
      } else {
        result.notes.push('UI buttons present after scroll; actual download/reader Blocked (no backend)');
      }
      result.screenshots.push(await screenshot(page, 'ac05-actions.png'));
    })
  );

  // AC-06
  report.cases.push(
    await runCase(browser, 'AC-06 narrow 375x700 (A+B media)', { width: 375, height: 700 }, 18, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 18);
      await sleep(50);
      let m = await measure(page);
      result.metrics = { before: m };
      if (!m.panel.overflowY.includes('auto') && !m.panel.overflowY.includes('scroll')) {
        result.status = 'Fail';
        result.notes.push(`expected panel overflow-y auto under max-height 820, got ${m.panel.overflowY}`);
      }
      if (m.header?.position !== 'sticky') {
        result.notes.push(`header position=${m.header?.position} (sticky expected under scheme B)`);
        if (m.header?.position !== 'sticky') result.status = 'Fail';
      }
      // Ensure history has usable height (design min ~120; impl uses min(40vh,240))
      if (m.list.clientHeight < 100) {
        result.status = 'Fail';
        result.notes.push(`history list too short: ${m.list.clientHeight}px`);
      }
      result.screenshots.push(await screenshot(page, 'ac06-narrow-before.png'));
      // Panel may need scroll to bring history into view first
      await page.evaluate(() => {
        const panel = document.getElementById('panel-file');
        const list = document.getElementById('historyList');
        panel.scrollTop = panel.scrollHeight;
        list.scrollTop = list.scrollHeight;
      });
      await sleep(100);
      m = await measure(page);
      result.metrics.after = m;
      result.screenshots.push(await screenshot(page, 'ac06-narrow-after.png'));
      if (m.lastItem?.tallerThanList) {
        result.status = 'Fail';
        result.notes.push(
          `last item taller than list viewport (${m.lastItem.rect.height} > ${m.list.clientHeight}) — scheme B min-height insufficient`
        );
      }
      if (!m.lastItem?.fullyInListViewport) {
        result.status = 'Fail';
        result.notes.push(
          `last item not fully in list viewport after A+B scroll (atEnd=${m.lastItem?.atListScrollEnd})`
        );
      }
      const checkOk = await page.evaluate(() => {
        const last = [...document.querySelectorAll('#historyList .history-item')].at(-1);
        const cb = last?.querySelector('.history-check');
        cb?.click();
        return !!cb?.checked;
      });
      if (!checkOk) {
        result.status = 'Fail';
        result.notes.push('could not check last item on narrow viewport');
      }
      result.notes.push(
        `panel.overflowY=${m.panel.overflowY} listH=${m.list.clientHeight} itemH=${m.lastItem?.rect?.height} canScrollList=${m.list.canScroll} canScrollPanel=${m.panel.canScroll}`
      );
    })
  );

  // Scheme A only at tall viewport
  report.cases.push(
    await runCase(browser, 'Layout scheme A only at height 900', { width: 1280, height: 900 }, 15, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 15);
      const m = await measure(page);
      result.metrics = m;
      if (m.panel.overflowY !== 'hidden') {
        result.status = 'Fail';
        result.notes.push(`expected panel overflow hidden at h=900, got ${m.panel.overflowY}`);
      }
      if (!m.list.canScroll) {
        result.status = 'Fail';
        result.notes.push('list should scroll under scheme A');
      }
      if (m.header?.position === 'sticky') {
        result.status = 'Fail';
        result.notes.push('sticky header should not apply above 820px height');
      }
    })
  );

  // NFR-07
  report.cases.push(
    await runCase(browser, 'NFR-07 text tab + body overflow isolation', { width: 1280, height: 900 }, 10, async (page, result) => {
      await gotoReady(page, base);
      const textMetrics = await page.evaluate(() => {
        const panel = document.getElementById('panel-text');
        const out = document.querySelector('.output-content');
        return {
          textActive: panel?.classList.contains('active'),
          htmlOverflow: getComputedStyle(document.documentElement).overflow,
          bodyOverflow: getComputedStyle(document.body).overflow,
          outputOverflow: out ? getComputedStyle(out).overflowY : null,
          pageScrollable: document.documentElement.scrollHeight > document.documentElement.clientHeight + 1,
        };
      });
      await openFileTab(page);
      await injectHistory(page, 10);
      await page.evaluate(() => {
        const btn =
          document.querySelector('.tab-btn[onclick*="text"]') || document.querySelectorAll('.tab-btn')[0];
        switchTab('text', btn);
      });
      await page.waitForSelector('#panel-text.active');
      const after = await page.evaluate(() => ({
        htmlOverflow: getComputedStyle(document.documentElement).overflow,
        bodyOverflow: getComputedStyle(document.body).overflow,
        textActive: document.getElementById('panel-text')?.classList.contains('active'),
      }));
      const reader = await page.evaluate(() => {
        const el = document.getElementById('readerOverlay') || document.querySelector('.reader-overlay');
        if (!el) return { exists: false };
        const cs = getComputedStyle(el);
        return { exists: true, display: cs.display };
      });
      result.metrics = { textMetrics, after, reader };
      result.screenshots.push(await screenshot(page, 'nfr07-text-tab.png'));
      if (textMetrics.htmlOverflow !== 'hidden' || textMetrics.bodyOverflow !== 'hidden') {
        result.status = 'Fail';
        result.notes.push('html/body overflow not hidden on text tab');
      }
      if (after.htmlOverflow !== 'hidden' || after.bodyOverflow !== 'hidden') {
        result.status = 'Fail';
        result.notes.push('html/body overflow changed after tab switch');
      }
      result.notes.push(`reader overlay present display=${reader.display}`);
    })
  );

  // NFR-04 keyboard
  report.cases.push(
    await runCase(browser, 'NFR-04 keyboard scroll on focused list', { width: 1280, height: 900 }, 20, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 20);
      await page.focus('#historyList');
      const before = await page.evaluate(() => document.getElementById('historyList').scrollTop);
      await page.keyboard.press('PageDown');
      await sleep(60);
      await page.keyboard.press('End');
      await sleep(60);
      const after = await measure(page);
      result.metrics = { beforeScrollTop: before, after };
      if (!(after.list.scrollTop > before) && !after.lastItem?.fullyInListViewport) {
        result.status = 'Fail';
        result.notes.push('PageDown/End did not scroll focused #historyList');
      } else {
        result.notes.push(`scrollTop ${before} → ${after.list.scrollTop}`);
      }
      result.screenshots.push(await screenshot(page, 'nfr04-keyboard.png'));
    })
  );

  // Extra: 768px width desktop height
  report.cases.push(
    await runCase(browser, 'AC-06 width 768 x height 900', { width: 768, height: 900 }, 16, async (page, result) => {
      await gotoReady(page, base);
      await openFileTab(page);
      await injectHistory(page, 16);
      await scrollListToBottom(page);
      const m = await measure(page);
      result.metrics = m;
      result.screenshots.push(await screenshot(page, 'ac06-768.png'));
      if (!m.list.canScroll && !m.lastItem?.fullyInListViewport) {
        result.status = 'Fail';
        result.notes.push('cannot scroll/reach last at 768px');
      }
      if (!m.lastItem?.fullyInListViewport) {
        result.status = 'Fail';
        result.notes.push('last item not visible after scroll at 768px');
      }
    })
  );

  await browser.close();
  server.close();

  report.finishedAt = new Date().toISOString();
  const summary = {
    pass: report.cases.filter((c) => c.status === 'Pass').length,
    fail: report.cases.filter((c) => c.status === 'Fail').length,
    blocked: report.cases.filter((c) => c.backend === 'Blocked').length,
  };
  report.summary = summary;
  const outJson = path.join(ARTIFACTS, 'history-list-scroll-qa-results.json');
  fs.writeFileSync(outJson, JSON.stringify(report, null, 2));
  console.log(JSON.stringify({ summary, cases: report.cases.map((c) => ({ name: c.name, status: c.status, notes: c.notes, backend: c.backend })) }, null, 2));
  console.log(`\nWrote ${outJson}`);
  if (summary.fail > 0) process.exitCode = 1;
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
