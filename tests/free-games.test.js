const test = require('node:test');
const assert = require('node:assert/strict');
const {combine} = require('../assets/js/free-games.js');
const stamp = '2026-12-19T20:00:00Z';
const now = Date.parse(stamp);
const offer = {title:'First', deadline:'2026-12-20T16:00:00Z', subscriptionRequired:null,
  claimUrl:'https://store.epicgames.com/en-US/p/first'};
const snapshot = {schemaVersion:2, checkedAt:stamp, lastAttemptAt:stamp, status:'complete', offers:[offer]};
const game = {id:1, title:'First (Epic Games Store) Giveaway', platforms:'Epic Games Store', status:'Active', type:'Game'};
const rows = (s, feed = []) => combine(feed, s, now).games;

test('independent Epic discovery, legacy compatibility and deduplication', () => {
  assert.equal(rows(snapshot)[0].kind, 'Verified');
  assert.equal(rows({checkedAt:stamp, offers:[offer]}, [game]).length, 1);
  assert.equal(rows(snapshot, [game])[0].feedId, 1);
  assert.equal(rows(snapshot, [{...game, title:'First Deluxe Edition'}]).length, 2);
  assert.equal(rows(snapshot, [{...game, description:'Amazon Prime'}]).length, 2);
});
test('partial results separate cached, pending, and newly verified games', () => {
  const partial = {...snapshot, status:'partial', pendingVerification:[{title:'Second'}],
    verifiedThisAttempt:[{...offer, title:'Third', claimUrl:offer.claimUrl+'-3'}]};
  assert.deepEqual(rows(partial).map(r=>r.kind), ['Verified','Cached','Pending verification']);
  assert.equal(rows({...partial, verifiedThisAttempt:[offer]})[0].kind, 'Verified');
  assert.equal(rows({...partial, pendingVerification:[{title:'First'}], verifiedThisAttempt:[offer]})[0].kind, 'Verified');
});
test('outages never turn into confirmed empty results', () => {
  assert.equal(rows(null, [game])[0].kind, 'Feed only');
  assert.equal(rows({...snapshot,status:'unavailable'})[0].kind, 'Cached');
  assert.match(combine([], {...snapshot,status:'confirmed_empty',offers:[]},now).message,/confirmed no/);
  assert.doesNotMatch(combine([], {offers:[],checkedAt:stamp},now).message,/confirmed no/);
});
test('expiry and the 30-hour cutoff are enforced', () => {
  const expired = {...offer,deadline:stamp};
  assert.equal(rows({...snapshot, offers:[expired]}, [game]).length, 0);
  assert.equal(rows({...snapshot,status:'unavailable',offers:[],lastComplete:{offers:[expired]}}, [game]).length, 0);
  assert.equal(rows({...snapshot,checkedAt:'2026-12-18T14:00:00Z'}).length,0);
  assert.equal(rows({...snapshot,checkedAt:'2026-12-20T00:00:00Z'}).length,0);
});
test('malformed claims and trials are excluded', () => {
  for (const bad of [{claimUrl:'javascript:alert(1)'},{deadline:'invalid'},{subscriptionRequired:'false'}]) {
    assert.equal(rows({...snapshot,offers:[{...offer,...bad}]}).length,0);
  }
  assert.equal(rows(null,[null,{...game,title:'Free weekend'}]).length,0);
});
