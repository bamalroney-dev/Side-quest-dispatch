/* GamerPower timestamps have no documented timezone: never infer one. */
(function () {
  'use strict';
  function storeOf(game) {
    const text = [game.title, game.description, game.instructions].join(' ');
    if (/prime gaming|amazon gaming|amazon prime|luna\.amazon|gaming\.amazon/i.test(text)) return 'Amazon Gaming';
    if (/Epic Games Store/i.test(game.platforms || '')) return 'Epic Games';
    return null;
  }
  // Read directly from the public branch so snapshot refreshes need no Pages rebuild.
  const epicSnapshotUrl = 'https://raw.githubusercontent.com/bamalroney-dev/Side-quest-dispatch/main/data/epic-free-games.json';
  const maxSnapshotAge = 30 * 60 * 60 * 1000;
  const centralTime = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Chicago', year: 'numeric', month: 'short', day: 'numeric',
    hour: 'numeric', minute: '2-digit', timeZoneName: 'short'
  });
  function titleKey(title) {
    return title.normalize('NFKC').toLowerCase().replace(/&/g, ' and ')
      .replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  }
  const EPIC = 'Epic Games';
  const official = 'https://store.epicgames.com/en-US/free-games';
  const key = title => titleKey(title.replace(/\s*\(Epic Games(?: Store)?\)\s*Giveaway\s*$/i, ''));
  const fresh = (date, now) => {
    const age = now - Date.parse(date);
    return typeof date === 'string' && date.endsWith('Z') && age >= 0 && age < maxSnapshotAge;
  };
  function eligible(game) {
    return game?.type === 'Game' && game.status === 'Active' && typeof game.title === 'string' &&
      key(game.title) && Number.isSafeInteger(game.id) && storeOf(game) &&
      !/free weekend|free trial|play for free until|beta access/i.test(game.title + ' ' + game.description);
  }
  function validOffer(o) {
    return typeof o?.title === 'string' && key(o.title) &&
      typeof o.deadline === 'string' && o.deadline.endsWith('Z') && Number.isFinite(Date.parse(o.deadline)) &&
      [true, false, null].includes(o.subscriptionRequired) &&
      typeof o.claimUrl === 'string' && /^https:\/\/store\.epicgames\.com\/en-US\/p\/[a-z0-9-]+$/.test(o.claimUrl);
  }
  function epicState(snapshot, now) {
    const rows = new Map(), expired = new Set();
    const result = {rows, expired, message: 'Epic verification unavailable.'};
    const v2 = snapshot?.schemaVersion === 2;
    if (!Array.isArray(snapshot?.offers) || ![undefined, 1, 2].includes(snapshot.schemaVersion)) return result;
    const state = v2 ? snapshot.status : 'legacy';
    if (v2 && !['complete', 'confirmed_empty', 'partial', 'unavailable'].includes(state)) return result;
    const attempt = v2 ? snapshot.lastAttemptAt : snapshot.checkedAt;
    const current = fresh(attempt, now);
    const incomplete = state === 'partial' || state === 'unavailable';
    let invalid = false;
    function add(list, date, kind) {
      if (!Array.isArray(list)) { invalid = true; return; }
      for (const o of list) {
        if (!validOffer(o)) { invalid = true; continue; }
        const name = key(o.title);
        if (Date.parse(o.deadline) <= now) { expired.add(name); continue; }
        if (!fresh(date, now)) continue;
        rows.set(name, {store: EPIC, title: o.title, offer: o, date, kind, id: 'epic:' + o.claimUrl});
      }
    }
    if (state !== 'confirmed_empty' && (!v2 || incomplete || current)) {
      add(snapshot.offers, snapshot.checkedAt, incomplete || !current ? 'Cached' : 'Verified');
    }
    for (const o of Array.isArray(snapshot.lastComplete?.offers) ? snapshot.lastComplete.offers : []) {
      if (validOffer(o) && Date.parse(o.deadline) <= now) expired.add(key(o.title));
    }
    if (state === 'partial' && current) {
      for (const item of Array.isArray(snapshot.pendingVerification) ? snapshot.pendingVerification : []) {
        if (typeof item?.title !== 'string' || !key(item.title)) continue;
        const name = key(item.title);
        if (!expired.has(name) && !rows.has(name)) {
          rows.set(name, {store: EPIC, title: item.title, kind: 'Pending verification', id: 'pending:' + name});
        }
      }
      add(snapshot.verifiedThisAttempt, attempt, 'Verified');
    }
    if (!current) result.message = 'Epic verification is out of date. Check the store for current offers.';
    else if (invalid) result.message = 'Some Epic records could not be verified.';
    else if (state === 'confirmed_empty' && !snapshot.offers.length) result.message = 'Epic confirmed no eligible US offers at the last check.';
    else if (state === 'partial') result.message = 'Epic verification is incomplete. Check pending listings at the store.';
    else if (state === 'unavailable') result.message = 'Epic verification unavailable. Cached offers use their original check time.';
    else if (rows.size) result.message = 'Epic US offers checked ' + centralTime.format(new Date(attempt)) + '.';
    else result.message = 'No current Epic verification available.';
    return result;
  }
  function combine(feed, snapshot, now = Date.now()) {
    const {rows, expired, message} = epicState(snapshot, now);
    const extra = [];
    for (const g of feed.filter(eligible)) {
      const store = storeOf(g), name = key(g.title);
      if (store === EPIC && rows.has(name)) {
        const row = rows.get(name);
        row.feedId = g.id;
        continue;
      }
      if (store === EPIC && expired.has(name)) continue;
      extra.push({id: g.id, store, title: g.title, kind: 'Feed only', feed: g});
    }
    const rank = {'Verified': 0, 'Cached': 1, 'Pending verification': 2};
    const epic = [...rows.values()].sort((a,b) => rank[a.kind] - rank[b.kind]);
    return {games: [...epic, ...extra], message};
  }
  if (typeof module !== 'undefined') module.exports = {storeOf, eligible, combine};
  if (typeof document === 'undefined') return;

  const byId = id => document.getElementById(id);
  const container = byId('games');
  let feed = [], snapshot, feedStatus = '', timer, storage = true;
  let claimed = {}, seen = [], previous = new Set();
  try {
    const marks = JSON.parse(localStorage.getItem('sqd-claimed') || '{}');
    const ids = JSON.parse(localStorage.getItem('sqd-seen') || '[]');
    if (marks && typeof marks === 'object' && !Array.isArray(marks)) claimed = marks;
    if (Array.isArray(ids)) seen = ids;
  } catch (_) { storage = false; }
  function persist(name, value) {
    try { localStorage.setItem(name, JSON.stringify(value)); } catch (_) { storage = false; }
  }
  function element(tag, text, style) {
    const el = document.createElement(tag);
    el.textContent = text;
    if (style) el.className = style;
    return el;
  }
  function cardFor(row) {
    const {id, store, title, kind, offer, feed: g} = row;
    const card = element('article', '');
    const isNew = previous.size && !previous.has(id) && !previous.has(row.feedId);
    card.append(element('div', store + (isNew ? ' · New' : ''), 'store-name'),
      element('h2', title), element('strong', kind === 'Verified' ? 'Listed by Epic' : kind, kind === 'Verified' ? 'verified' : 'other'));
    let href, action;
    if (offer) {
      card.append(element('p', 'Claim by ' + centralTime.format(new Date(offer.deadline))),
        element('p', offer.subscriptionRequired === null ? 'Check Epic for claim terms' :
          offer.subscriptionRequired ? 'Subscription required' : 'No subscription required · Epic account required'),
        element('small', 'Epic promotions feed checked · ' + centralTime.format(new Date(row.date))));
      href = offer.claimUrl;
      action = kind === 'Cached' ? 'Check availability on Epic' : 'Claim on Epic';
    } else if (g) {
      if (g.description) card.append(element('p', g.description));
      card.append(element('p', store === EPIC ? 'Check Epic for claim terms' : 'Prime may be required'),
        element('small', g.end_date && g.end_date !== 'N/A' ? 'Feed deadline ' + g.end_date + ' (timezone unspecified)' : 'Check the store for the deadline'));
      try {
        const url = new URL(g.open_giveaway_url);
        if (url.origin === 'https://www.gamerpower.com') href = url.href;
      } catch (_) { /* Ignore invalid third-party links. */ }
      action = 'View feed listing';
    } else {
      card.append(element('p', 'Availability and claim terms are unconfirmed.'));
      href = official;
      action = 'Check Epic offers';
    }
    const actions = element('div', '', 'offer-actions');
    if (href) {
      const link = element('a', action + ' ↗');
      link.href = href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      actions.append(link);
    }
    if (offer || g) {
      const button = element('button', claimed[id] ? 'Undo claimed mark' : 'Mark claimed');
      button.type = 'button';
      button.onclick = () => {
        claimed[id] = !claimed[id];
        if (row.feedId != null) claimed[row.feedId] = claimed[id];
        persist('sqd-claimed', claimed);
        render();
      };
      actions.append(button);
    }
    card.append(actions);
    return card;
  }
  function render() {
    const now = Date.now();
    const {games, message} = combine(feed, snapshot, now);
    const store = byId('store').value;
    const filtered = games.filter(g => (store === 'all' || store === g.store) &&
      (!byId('hide').checked || !claimed[g.id]));
    byId('coverage').hidden = store === 'Amazon Gaming';
    byId('coverage').textContent = snapshot === undefined ? 'Checking Epic offers…' : message;
    byId('status').textContent = feedStatus + ' · ' + filtered.length + ' shown' +
      (storage ? '' : ' · Browser storage unavailable');
    container.replaceChildren(...filtered.map(cardFor));
    if (!filtered.length) container.append(element('p', 'No listings match the current filters.'));
    clearTimeout(timer);
    const changes = games.filter(g => g.offer).map(g => Date.parse(g.offer.deadline));
    for (const d of [snapshot?.checkedAt, snapshot?.lastAttemptAt]) changes.push(Date.parse(d) + maxSnapshotAge);
    const next = Math.min(...changes.filter(t => t > now));
    if (Number.isFinite(next)) timer = setTimeout(render, Math.min(next - now + 10, 2147483647));
  }
  async function request(url, timeout) {
    const response = await fetch(url, {signal: AbortSignal.timeout(timeout)});
    if (!response.ok) throw Error('Unavailable');
    return response.json();
  }
  async function load() {
    byId('refresh').disabled = true;
    previous = new Set(seen);
    feedStatus = 'Checking feed…';
    const feedTask = request('https://www.gamerpower.com/api/giveaways?type=game', 20000).then(data => {
      if (!Array.isArray(data) && Number(data?.status) !== 201) throw Error('Invalid feed');
      feed = Array.isArray(data) ? data : [];
      feedStatus = 'Feed checked ' + centralTime.format(new Date());
    }).catch(() => { feed = []; feedStatus = 'GamerPower feed unavailable'; });
    const epicTask = request(epicSnapshotUrl, 5000).then(data => { snapshot = data; })
      .catch(() => { snapshot = null; });
    function update() {
      const {games} = combine(feed, snapshot);
      for (const g of games) {
        if (g.feedId != null && claimed[g.id] == null && claimed[g.feedId]) claimed[g.id] = true;
      }
      seen = [...new Set([...seen, ...games.map(g => g.id)])];
      persist('sqd-seen', seen);
      persist('sqd-claimed', claimed);
      render();
    }
    try { await Promise.allSettled([feedTask.then(update), epicTask.then(update)]); }
    finally { byId('refresh').disabled = false; }
  }
  byId('store').onchange = render;
  byId('hide').onchange = render;
  byId('refresh').onclick = load;
  document.addEventListener('visibilitychange', () => { if (!document.hidden) render(); });
  load();
})();
