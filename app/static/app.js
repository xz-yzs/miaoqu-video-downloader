/* 秒取 MIAOQU — 前端交互（原生 JS，零构建） */
(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const ACTIVE = new Set(['queued', 'downloading', 'processing']);
  const STATUS_TEXT = {
    queued: '排队中',
    downloading: '下载中',
    processing: '合并中',
    done: '已完成',
    error: '失败',
    cancelled: '已取消',
  };

  const state = {
    token: localStorage.getItem('miaoqu_pro') || '',
    quota: null,
    current: null,
    quality: 'best',
    jobs: [],
    retry: new Map(),
    pollTimer: null,
    busy: false,
  };

  // ---------------------------------------------------------------- 工具
  const esc = (s) =>
    String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const fmtSize = (n) => {
    n = Number(n) || 0;
    if (!n) return '—';
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return `${n.toFixed(i === 0 ? 0 : 1)}${units[i]}`;
  };

  const fmtSpeed = (n) => (n ? `${fmtSize(n)}/s` : '—');

  const fmtEta = (s) => {
    if (s === null || s === undefined || s < 0) return '—';
    if (s < 60) return `${Math.round(s)}s`;
    return `${Math.floor(s / 60)}m${String(Math.round(s % 60)).padStart(2, '0')}s`;
  };

  function toast(msg, kind = '') {
    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $('#toastWrap').appendChild(el);
    setTimeout(() => {
      el.style.transition = 'opacity .25s, transform .25s';
      el.style.opacity = '0';
      el.style.transform = 'translateY(8px)';
      setTimeout(() => el.remove(), 260);
    }, 2800);
  }

  async function api(path, { method = 'GET', body, timeout = 60000 } = {}) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeout);
    try {
      const res = await fetch(path, {
        method,
        headers: {
          'Content-Type': 'application/json',
          ...(state.token ? { 'X-Miaoqu-Pro': state.token } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
        signal: ctrl.signal,
      });
      let data = null;
      try { data = await res.json(); } catch { data = null; }
      if (!res.ok) {
        const err = new Error((data && data.error) || `请求失败（${res.status}）`);
        err.status = res.status;
        err.data = data || {};
        throw err;
      }
      return data;
    } finally {
      clearTimeout(timer);
    }
  }

  // ---------------------------------------------------------------- 解析输入
  function extractUrls(text) {
    const found = String(text).match(/https?:\/\/[^\s<>"'）)】]+/g) || [];
    return [...new Set(found.map((u) => u.replace(/[，。,.、；;！!？?]+$/, '')))];
  }

  // ---------------------------------------------------------------- 额度
  async function refreshQuota() {
    try {
      const q = await api('/api/quota');
      state.quota = q;
      const pill = $('#quotaPill');
      const text = $('#quotaText');
      const micro = $('#heroMicro');
      const btn = $('#proBtn');
      pill.classList.toggle('is-pro', q.pro);
      pill.classList.toggle('is-low', !q.pro && q.left <= 1);
      if (q.pro) {
        text.textContent = 'PRO · 已解锁';
        btn.textContent = 'Pro 权益';
        if (micro) {
          micro.className = 'hero-micro is-pro';
          micro.innerHTML = 'Pro 权益已生效 · <b>不限次数</b>、4K、批量全开';
        }
      } else {
        if (q.left <= 0) text.textContent = '今日额度已用完';
        else if (q.left <= 1) text.textContent = `今天只剩 ${q.left} 次`;
        else if (q.today_used === 0) text.textContent = `每天免费 ${q.free_daily} 次`;
        else text.textContent = `今日剩余 ${q.left}/${q.free_daily} 次`;
        btn.textContent = '解锁 Pro';
        if (micro) {
          micro.className = `hero-micro${q.left <= 1 ? ' is-low' : ''}`;
          micro.innerHTML = q.left > 0
            ? `今天还可免费下载 <b>${q.left}</b> 个视频 · 不用注册`
            : '今天的免费额度用完了 · <b>升级 Pro 不限次数</b>';
        }
      }
      const note = $('#remainNote');
      if (note && state.current) updateRemainNote();
      $('#grabHint').textContent = q.pro ? 'Pro · 一次最多 10 条' : '单条免费 · Pro 支持一次 10 条';
    } catch {
      /* 额度接口失败不影响主流程 */
    }
  }

  function updateRemainNote() {
    const note = $('#remainNote');
    if (!note || !state.quota) return;
    if (state.quota.pro) {
      note.textContent = 'Pro 权益 · 不限次数';
      return;
    }
    note.textContent = state.quota.left > 0
      ? `今日还剩 ${state.quota.left} 次免费额度`
      : '今日免费额度已用完';
  }

  // ---------------------------------------------------------------- 解析
  async function doParse(rawText) {
    if (state.busy) return;
    const urls = extractUrls(rawText);
    if (!urls.length) {
      toast('没找到链接，请粘贴完整的视频地址', 'err');
      return;
    }
    let target = urls[0];
    if (urls.length > 1) {
      if (!state.quota?.pro) {
        toast('批量解析是 Pro 权益，先帮你解析第一条', '');
        openModal();
      } else if (state.quota?.pro) {
        target = urls[0];
        toast(`检测到 ${urls.length} 条链接，先解析第一条`, '');
      }
    }

    state.busy = true;
    const btn = $('#parseBtn');
    btn.disabled = true;
    btn.querySelector('.btn-label').textContent = '解析中…';

    try {
      let info = await api('/api/parse', { method: 'POST', body: { url: target } });
      if (info.kind === 'playlist') {
        const first = (info.entries || [])[0];
        if (!first) throw new Error('这个合集里没有可用的视频');
        toast(`这是合集（${info.count} 个视频），先取第一个`, '');
        info = await api('/api/parse', { method: 'POST', body: { url: first.url } });
      }
      if (info.kind !== 'video') throw new Error('没有拿到视频信息');
      state.current = info;
      state.quality = pickDefaultQuality(info.quality_options || []);
      renderResult(info);
      $('#resultEmpty').hidden = true;
      $('#resultContent').hidden = false;
      // 输入框和结果框在同一屏；只有结果没露出来时才滚动
      const rp = $('#resultPanel');
      if (rp) {
        const rect = rp.getBoundingClientRect();
        if (rect.top > window.innerHeight - 40) {
          rp.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
      }
      refreshQuota();
    } catch (e) {
      if (e.status === 402) openModal();
      if (e.status === 429) toast(e.message || '太频繁了，稍后再试', 'err');
      else toast(e.message || '解析失败', 'err');
    } finally {
      state.busy = false;
      btn.disabled = false;
      btn.querySelector('.btn-label').textContent = '解析链接';
    }
  }

  function pickDefaultQuality(options) {
    const video = options.filter((o) => o.kind === 'video' && !o.locked);
    const concrete = video.find((o) => o.key !== 'best');
    return (concrete || video[0] || options[0] || { key: 'best' }).key;
  }

  function renderResult(info) {
    $('#rTitle').textContent = info.title || '未命名视频';
    $('#rUploader').textContent = info.uploader || '未知作者';
    $('#rDuration').textContent = info.duration_string || '—';
    $('#rExtractor').textContent = (info.extractor || 'VIDEO').toUpperCase();
    const thumb = $('#rThumb');
    if (info.thumbnail) {
      thumb.style.backgroundImage = `url("${info.thumbnail}")`;
      thumb.querySelector('.r-play')?.remove();
    }
    const best = (info.formats || [])[0];
    $('#rSize').textContent = best && best.filesize_string && best.filesize_string !== '—'
      ? `最高 ${best.label} · 约 ${best.filesize_string}`
      : `最高 ${best ? best.label : '—'}`;

    const list = $('#qualityList');
    list.innerHTML = '';
    (info.quality_options || []).forEach((opt) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = `qopt${opt.locked ? ' is-locked' : ''}${opt.key === state.quality ? ' is-active' : ''}`;
      b.dataset.key = opt.key;
      const sub = opt.kind === 'audio'
        ? 'MP3'
        : [opt.ext?.toUpperCase(), opt.filesize_string].filter((x) => x && x !== '—').join(' · ');
      b.innerHTML = `<strong>${esc(opt.label)}</strong><span>${esc(sub || '自动')}</span>`;
      b.addEventListener('click', () => {
        if (opt.locked) { openModal(); return; }
        state.quality = opt.key;
        $$('.qopt', list).forEach((n) => n.classList.toggle('is-active', n.dataset.key === opt.key));
      });
      list.appendChild(b);
    });

    const note = $('#qualityNote');
    if (!info.has_ffmpeg) note.textContent = '未检测到 ffmpeg，高清合并会降级';
    else if (!state.quota?.pro) note.textContent = `免费版最高 ${info.free_max_height || 1080}P`;
    else note.textContent = 'Pro · 全部清晰度可用';

    updateRemainNote();
    $('#insightBody').hidden = true;
    $('#insightEmpty').hidden = false;
  }

  // ---------------------------------------------------------------- 下载
  async function startDownload() {
    const info = state.current;
    if (!info) return;
    const opt = (info.quality_options || []).find((o) => o.key === state.quality) || { kind: 'video' };
    const btn = $('#downloadBtn');
    btn.disabled = true;
    try {
      const data = await api('/api/download', {
        method: 'POST',
        body: {
          url: info.webpage_url || info.url,
          quality: state.quality,
          kind: opt.kind || 'video',
          title: info.title,
          thumb: info.thumbnail || '',
          duration: info.duration || 0,
          extractor: info.extractor || '',
        },
      });
      state.retry.set(data.job.id, {
        url: info.webpage_url,
        quality: state.quality,
        kind: opt.kind || 'video',
        title: info.title,
        thumb: info.thumbnail || '',
        duration: info.duration || 0,
        extractor: info.extractor || '',
      });
      toast('已加入下载队列', 'ok');
      await pollOnce();
      startPolling();
      const qp = $('.queue-panel');
      if (qp && window.innerWidth <= 1024) qp.scrollIntoView({ behavior: 'smooth', block: 'start' });
      refreshQuota();
    } catch (e) {
      if (e.status === 402) {
        openModal();
        toast(e.message || '这需要 Pro 权益', '');
      } else {
        toast(e.message || '提交下载失败', 'err');
      }
    } finally {
      btn.disabled = false;
    }
  }

  async function cancelJob(id) {
    try {
      await api(`/api/jobs/${id}`, { method: 'DELETE' });
      toast('已取消', '');
      await pollOnce();
    } catch (e) {
      toast(e.message || '取消失败', 'err');
    }
  }

  async function retryJob(id) {
    const params = state.retry.get(id);
    if (!params) return;
    try {
      const data = await api('/api/download', { method: 'POST', body: params });
      state.retry.set(data.job.id, params);
      toast('已重新加入队列', 'ok');
      await pollOnce();
      startPolling();
    } catch (e) {
      toast(e.message || '重试失败', 'err');
    }
  }

  // ---------------------------------------------------------------- 队列
  async function pollOnce() {
    try {
      const data = await api('/api/jobs', { timeout: 15000 });
      // 保留历史上已完成的条目，避免刷新页面就"消失"
      const seen = new Set(data.jobs.map((j) => j.id));
      const keep = state.jobs.filter((j) => !seen.has(j.id) && j.status === 'done');
      state.jobs = [...data.jobs, ...keep].slice(0, 30);
      renderQueue();
    } catch {
      /* 轮询失败静默重试 */
    }
  }

  function startPolling() {
    if (state.pollTimer) return;
    state.pollTimer = setInterval(async () => {
      await pollOnce();
      const hasActive = state.jobs.some((j) => ACTIVE.has(j.status));
      if (!hasActive) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
      }
    }, 900);
  }

  function renderQueue() {
    const list = $('#queueList');
    // 取消掉的任务不再占着队列，避免误导"卡住了"
    const items = state.jobs.filter((j) => j.status !== 'cancelled');
    $('#queueCount').textContent = String(items.length);
    if (!items.length) {
      list.innerHTML = '<p class="queue-empty">队列是空的。解析一个链接，任务会出现在这里。</p>';
      return;
    }
    list.innerHTML = '';
    items.forEach((job) => {
      const el = document.createElement('div');
      el.className = 'job';
      el.dataset.id = job.id;
      const active = ACTIVE.has(job.status);
      const pct = job.status === 'done' ? 100 : job.progress || 0;
      const label = job.title || job.filename || job.url || '未命名任务';
      const metaRight = active
        ? `${fmtSpeed(job.speed)} · 剩余 ${fmtEta(job.eta)}`
        : job.status === 'done'
          ? `${job.filesize_string || fmtSize(job.filesize)} · 已保存`
          : '';

      el.innerHTML = `
        <div class="job-top">
          <div class="job-title"></div>
          ${active ? '<button class="job-x" title="取消">✕</button>' : ''}
        </div>
        <div class="barcode job-bar${job.status === 'done' ? ' is-done' : job.status === 'error' ? ' is-error' : ''}">
          <i style="--p:${pct}%"></i>
        </div>
        <div class="job-meta">
          <span class="job-status ${job.status}">${STATUS_TEXT[job.status] || job.status}</span>
          <span>${esc(metaRight)}</span>
        </div>
        ${job.status === 'error' && job.error ? `<div class="job-error">${esc(job.error)}</div>` : ''}
      `;
      el.querySelector('.job-title').textContent = label;

      if (active) {
        el.querySelector('.job-x')?.addEventListener('click', () => cancelJob(job.id));
      }
      if (job.status === 'done') {
        const actions = document.createElement('div');
        actions.className = 'job-actions';
        const a = document.createElement('a');
        a.className = 'btn btn-primary';
        a.href = `/api/file/${job.id}`;
        a.setAttribute('download', '');
        a.textContent = '保存文件';
        actions.appendChild(a);
        el.appendChild(actions);
      }
      if (job.status === 'error' && state.retry.has(job.id)) {
        const actions = document.createElement('div');
        actions.className = 'job-actions';
        const b = document.createElement('button');
        b.className = 'btn btn-ghost';
        b.textContent = '重试';
        b.addEventListener('click', () => retryJob(job.id));
        actions.appendChild(b);
        el.appendChild(actions);
      }
      list.appendChild(el);
    });
  }

  async function loadHistory() {
    try {
      const data = await api('/api/library', { timeout: 15000 });
      const history = (data.items || []).map((m) => ({
        id: m.id,
        title: m.title,
        status: 'done',
        filesize: m.filesize,
        filesize_string: m.filesize_string,
        progress: 100,
        filename: m.filename,
      }));
      const ids = new Set(state.jobs.map((j) => j.id));
      state.jobs = [...state.jobs, ...history.filter((h) => !ids.has(h.id))].slice(0, 30);
      if (history.length) renderQueue();
    } catch {
      /* 历史加载失败无所谓 */
    }
  }

  // ---------------------------------------------------------------- 摘要
  async function doSummary() {
    if (!state.current) return;
    const btn = $('#summaryBtn');
    btn.disabled = true;
    btn.querySelector('span').textContent = '生成中…';
    try {
      const data = await api('/api/insight', {
        method: 'POST',
        body: { url: state.current.webpage_url, action: 'summary' },
        timeout: 120000,
      });
      const body = $('#insightBody');
      $('#insightEmpty').hidden = true;
      body.hidden = false;
      if (data.mode === 'unavailable') {
        body.innerHTML = `<p class="insight-empty">${esc(data.note || '没有字幕，无法总结')}</p>`;
      } else if (data.mode === 'llm') {
        body.innerHTML = `<div>${esc(data.summary)}</div><div class="insight-note">由 ${esc(data.model)} 生成 · 字幕 ${data.characters} 字</div>`;
      } else {
        const bullets = (data.bullets || []).map((b) => `<li>${esc(b)}</li>`).join('');
        body.innerHTML = `<ul>${bullets}</ul><div class="insight-note">${esc(data.note || '')}</div>`;
      }
    } catch (e) {
      if (e.status === 402) { openModal(); toast('视频摘要是 Pro 权益', ''); }
      else if (e.status === 501) toast(e.message, '');
      else toast(e.message || '摘要生成失败', 'err');
    } finally {
      btn.disabled = false;
      btn.querySelector('span').textContent = '生成摘要';
    }
  }

  // ---------------------------------------------------------------- 会员
  function openModal() {
    $('#modal').hidden = false;
    setTimeout(() => $('#redeemInput')?.focus(), 60);
  }
  function closeModal() { $('#modal').hidden = true; }

  async function redeem() {
    const code = $('#redeemInput').value.trim();
    if (!code) { toast('请输入兑换码', 'err'); return; }
    try {
      const data = await api('/api/redeem', { method: 'POST', body: { code } });
      state.token = data.token;
      localStorage.setItem('miaoqu_pro', data.token);
      closeModal();
      toast(`Pro 已解锁，有效期 ${data.days} 天`, 'ok');
      await refreshQuota();
      if (state.current) {
        // 重新解析一次，让 4K 选项解锁
        const info = await api('/api/parse', { method: 'POST', body: { url: state.current.webpage_url } });
        state.current = info;
        state.quality = pickDefaultQuality(info.quality_options || []);
        renderResult(info);
      }
    } catch (e) {
      toast(e.message || '兑换失败', 'err');
    }
  }

  // ---------------------------------------------------------------- 二维码 / 健康
  async function loadQr() {
    const box = $('#qrBox');
    if (!box) return;
    const origin = location.origin.startsWith('http://127.0.0.1') || location.origin.includes('localhost')
      ? location.origin
      : location.origin;
    try {
      const res = await fetch(`/api/qr?data=${encodeURIComponent(origin)}`);
      if (!res.ok) throw new Error('qr');
      box.innerHTML = await res.text();
    } catch {
      box.innerHTML = '<span style="font-size:9px;color:#666;text-align:center;line-height:1.2">二维码<br/>不可用</span>';
    }
  }

  async function loadHealth() {
    const line = $('#healthLine');
    try {
      const h = await api('/api/health', { timeout: 8000 });
      line.textContent = `yt-dlp ${h.ytdlp || '—'} · ffmpeg ${h.ffmpeg ? '✓' : '✗'} · 抖音桥 ${h.browser ? '✓' : '✗'} · 并发 ${h.concurrency}`;
    } catch {
      line.textContent = '服务未连接';
    }
  }

  // ---------------------------------------------------------------- 绑定
  function bind() {
    const form = $('#grabber');
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      doParse($('#urlInput').value);
    });

    $('#urlInput').addEventListener('keydown', (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
        e.preventDefault();
        doParse($('#urlInput').value);
      }
    });

    $$('.chip[data-sample]').forEach((chip) => {
      chip.addEventListener('click', () => {
        $('#urlInput').value = chip.dataset.sample;
        doParse(chip.dataset.sample);
      });
    });

    $('#downloadBtn').addEventListener('click', startDownload);
    $('#summaryBtn').addEventListener('click', doSummary);
    $('#proBtn').addEventListener('click', openModal);
    $$('[data-upgrade]').forEach((b) => b.addEventListener('click', openModal));
    $('#redeemBtn').addEventListener('click', redeem);
    $('#redeemInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') redeem(); });
    $$('[data-close]').forEach((n) => n.addEventListener('click', closeModal));
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

    $('#mobileCta').addEventListener('click', () => {
      $('#urlInput').scrollIntoView({ behavior: 'smooth', block: 'center' });
      setTimeout(() => $('#urlInput').focus(), 320);
    });
  }

  async function init() {
    bind();
    await refreshQuota();
    await pollOnce();
    if (state.jobs.some((j) => ACTIVE.has(j.status))) startPolling();
    await loadHistory();
    loadQr();
    loadHealth();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
