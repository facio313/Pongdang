import assert from 'node:assert/strict';
import test from 'node:test';
import {
  ALTERNATIVE_LABEL,
  TIDE_DISCLAIMER,
  activityHeadline,
  activityRecommendationDisplay,
  alternativeGroups,
  alternativeText,
  choiceReason,
  missingChoiceHeadline,
  recommendationLookupWarning,
  rejectionReason,
  spotConditionDisplay,
  tideLine,
  beachSeasonLine,
  waterActivityPolicy,
} from '../src/recommendationText.ts';

test('walking names the place context and states the limits of its weather score', () => {
  const rec = { place_kind: 'beach', choice: { activity: 'walk' }, reasons: [{ code: 'walking_weather_only', activity: 'walk' }] };
  assert.equal(activityHeadline('walk', rec), '해변 걷기');
  assert.equal(activityHeadline('walk', { place_kind: 'valley' }), '물길 따라 걷기');
  assert.match(choiceReason(rec).text, /기온·바람·강수/);
  assert.match(choiceReason(rec).text, /산책로 개방과 통행 상태/);
});

test('a deferred swimming score keeps its numeric evidence with an operating qualifier', () => {
  const conditions = { condition_score: { score: 75.6, status: 'evaluated' } };
  assert.deepEqual(activityRecommendationDisplay(conditions, { demoted: false, needs_confirmation: true, rules_applied: ['beach_season_unconfirmed'] }),
    { score: 75.6, eligibility: '수영 운영 확인 필요' });
});

test('place details retain received evidence when missing waves prevent a recommendation', () => {
  const conditions = { activity: 'swim', condition_score: { score: 76.8, status: 'partial' } };
  const data = { choice: null, conditions: [conditions], ranked: [{ activity: 'swim', dropped: true, rules_applied: ['essential_measurement_missing'] }] };
  assert.equal(spotConditionDisplay(data).conditions, conditions);
  assert.equal(spotConditionDisplay(data).score, null);
  assert.equal(conditions.condition_score.score, 76.8);
  assert.deepEqual(spotConditionDisplay(undefined), { conditions: undefined, score: null });
});

test('place details show only the chosen eligible activity score, including zero', () => {
  const swimming = { activity: 'swim', condition_score: { score: 95, status: 'partial' } };
  const rest = { activity: 'relax', condition_score: { score: 0, status: 'evaluated' } };
  const data = { choice: { activity: 'relax', score: 0 }, conditions: [swimming, rest], ranked: [{ activity: 'relax', dropped: false }] };
  assert.deepEqual(spotConditionDisplay(data), { conditions: rest, score: 0 });
  assert.equal(spotConditionDisplay({ ...data, conditions: [swimming] }).score, null);
  assert.equal(spotConditionDisplay({ ...data, ranked: [{ activity: 'relax', dropped: true, rules_applied: ['activity_blocked'] }] }).score, null);
});

test('excluded activities never reappear as numeric recommendations while their source score stays intact', () => {
  const conditions = {
    support_status: 'supported',
    condition_score: { status: 'partial', score: 98.5 },
  };
  const ranked = { dropped: true, rules_applied: ['essential_measurement_missing'] };
  assert.deepEqual(activityRecommendationDisplay(conditions, ranked), {
    score: null, eligibility: '추천 제외 · 필수 근거 부족',
  });
  assert.equal(conditions.condition_score.score, 98.5);
  assert.deepEqual(activityRecommendationDisplay(conditions, {
    ...ranked, rules_applied: ['water_too_cold_for_immersion'],
  }), { score: null, eligibility: '추천 제외 · 수온 기준 미충족' });
  assert.deepEqual(activityRecommendationDisplay(conditions, {
    ...ranked, rules_applied: ['activity_not_offered_at_place'],
  }), { score: null, eligibility: '이 장소에서 하지 않는 활동' });
  assert.deepEqual(activityRecommendationDisplay(conditions, {
    ...ranked, rules_applied: ['new_server_rule'],
  }), { score: null, eligibility: '추천 제외' });
});

test('an unconfirmed opening season keeps the score and says what is unknown', () => {
  // 점수를 지우면 「자료가 없다」로 읽혀 다른 사실이 됩니다. 조건은 실제로
  // 좋을 수 있고, 모르는 것은 개장입니다.
  const conditions = {
    support_status: 'supported',
    condition_score: { status: 'evaluated', score: 93.8 },
  };
  assert.deepEqual(activityRecommendationDisplay(conditions, {
    dropped: false,
    needs_confirmation: true,
    rules_applied: ['beach_season_unconfirmed'],
  }), { score: 93.8, eligibility: '수영 운영 확인 필요' });

  // 후보에서 빠진 쪽이 먼저입니다 -- 둘이 겹치면 빠진 사실이 더 센 말입니다.
  assert.deepEqual(activityRecommendationDisplay(conditions, {
    dropped: true,
    needs_confirmation: true,
    rules_applied: ['water_too_cold_for_immersion', 'beach_season_unconfirmed'],
  }), { score: null, eligibility: '추천 제외 · 수온 기준 미충족' });
});

test('unsupported and unavailable activities show their evidence state without inventing safety judgments', () => {
  const conditions = { support_status: 'unsupported', condition_score: { status: 'partial', score: 97 } };
  assert.deepEqual(activityRecommendationDisplay(conditions), { score: null, eligibility: '활동 미지원' });
  assert.equal(conditions.condition_score.score, 97);
  assert.deepEqual(activityRecommendationDisplay({ condition_score: { status: 'unavailable', score: null } }), {
    score: null, eligibility: '산정 불가 · 근거 부족',
  });
  assert.deepEqual(activityRecommendationDisplay({ condition_score: { status: 'blocked', score: null } }, {
    dropped: true, rules_applied: ['activity_blocked'],
  }), { score: null, eligibility: '산정 보류 · 공식 제한 또는 활동 미지원' });
  assert.deepEqual(activityRecommendationDisplay(undefined), { score: null });
});

test('tide demotion and partial coverage do not change an eligible activity score', () => {
  const conditions = { condition_score: { status: 'partial', score: 76.3 } };
  assert.deepEqual(activityRecommendationDisplay(conditions, {
    dropped: false, demoted: true, rules_applied: ['tide_phase_product_rule'],
  }), { score: 76.3 });
  assert.deepEqual(activityRecommendationDisplay({ condition_score: { status: 'evaluated', score: 0 } }, {
    dropped: false, rules_applied: [],
  }), { score: 0 });
});

const reason = (code, extra = {}) => ({
  code, activity: null, rival: null, metric: null, label: null, value: null,
  unit: null, threshold: null, station_name: null, relation: null,
  distance_km: null, minutes: null, ...extra,
});

const recommendation = (changes = {}) => ({
  contract_version: 'water-recommendation.v1',
  model_id: 'pongdang-activity-recommendation', model_version: '1.0.0',
  scientific_validation: 'not_evaluated',
  spot_id: 1, place_name: '소프트웨어 고정값', place_kind: 'beach',
  at: '2026-01-02T00:00:00+00:00', as_of: '2026-01-02T00:00:00+00:00',
  mode: 'observation',
  choice: { activity: 'swim', score: 82, status: 'evaluated' },
  ranked: [], reasons: [], tide: null, alternatives: [],
  rules: [], limitations: [], reason_codes: [],
  ...changes,
});

const tide = (changes = {}) => ({
  status: 'available', phase: 'near_high',
  minutes_to_high: 40, minutes_to_low: 380,
  minutes_since_high: null, minutes_since_low: null,
  high_at: null, low_at: null, height: 1.2, unit: 'm',
  station_name: '소프트웨어 고정값', spatial_relation: 'nearby_station_context',
  distance_km: 2, reason_codes: ['events_are_not_safe_activity_windows'],
  ...changes,
});

test('a failed tide lookup is explicit without erasing the available score', () => {
  const rec = recommendation({ reasons: [reason('tide_lookup_unavailable')] });
  assert.equal(rec.choice.score, 82);
  assert.deepEqual(tideLine(rec), {
    code: 'tide_lookup_unavailable',
    text: '간조·만조 조회에 실패해 물때 기준은 적용하지 않았습니다. 표시된 점수는 안전 판정이 아닙니다.',
  });
  assert.equal(tideLine(recommendation()), null);
});

test('optional context failures are disclosed without claiming the scores failed', () => {
  for (const code of ['place_lookup_unavailable', 'alternatives_lookup_unavailable',
    'alternative_conditions_unavailable', 'recommendation_context_unavailable']) {
    const rec = recommendation({ reason_codes: [code] });
    assert.equal(recommendationLookupWarning(rec),
      '추천 보조 자료 일부를 불러오지 못했습니다. 확인된 활동 점수와 지표를 표시합니다.');
    assert.equal(rec.choice.score, 82);
    assert.equal(recommendationLookupWarning(recommendation({ reasons: [reason(code)] })),
      recommendationLookupWarning(rec));
  }
  assert.equal(recommendationLookupWarning(recommendation()), null);
});

test('a chosen activity with no server reason gets no invented sentence', () => {
  // 모르는 것을 「좋아서」로 바꾸면 근거가 아니라 넘겨짚기가 됩니다.
  assert.equal(choiceReason(recommendation()), null);
  assert.equal(choiceReason(undefined), null);
  assert.equal(rejectionReason(recommendation()), null);
  assert.equal(tideLine(recommendation()), null);
});

test('the waves say which of swimming and surfing today is', () => {
  const surf = choiceReason(recommendation({
    choice: { activity: 'surf', score: 88, status: 'evaluated' },
    reasons: [
      reason('wave_favours_surf', { activity: 'surf', rival: 'swim', label: '파고', value: 1.1, unit: 'm', threshold: 20 }),
      reason('wave_period_context', { activity: 'surf', label: '파주기', value: 9.2, unit: 's' }),
    ],
  }));
  assert.equal(surf.code, 'wave_favours_surf');
  assert.equal(surf.text, '파고 1.1m · 파주기 9.2s — 오늘은 수영보다 서핑에 맞는 파도예요');

  const swim = choiceReason(recommendation({
    reasons: [reason('wave_favours_swim', { activity: 'swim', rival: 'surf', label: '파고', value: 0.2, unit: 'm' })],
  }));
  assert.match(swim.text, /^파고 0\.2m — 파도가 잔잔해서 바다 수영에 맞아요$/);
});

test('water priority explanation states the policy without implying entry permission or an unseen rival score', () => {
  for (const rival of ['relax', 'rafting', 'onsen', null]) {
    const line = choiceReason(recommendation({
      reasons: [reason('water_activity_preferred', { activity: 'swim', rival, value: 82, threshold: 40 })],
    }));
    assert.equal(line.text, '물 활동 우선 기준에 따라 수영을 먼저 제안해요.');
    assert.doesNotMatch(line.text, /물에 들어갈 수|점수가 더 높/);
  }
});

test('a water activity below the bar explains itself with the numbers it used', () => {
  // 「물이면 물」을 기대한 사용자에게 왜 오늘은 아닌지를 수치로 말합니다.
  const line = rejectionReason(recommendation({
    reasons: [
      reason('water_preference_not_applied', { activity: 'swim', value: 22.4, threshold: 40 }),
      reason('water_preference_not_applied', { activity: 'surf', value: 31.3, threshold: 40 }),
    ],
  }));
  // 가장 높은 쪽 하나를 대표로 씁니다 -- 가장 아까운 활동이 그것입니다.
  assert.match(line.text, /^서핑 조건이 31.3점으로 40점에 못 미쳐/);

  // 가산을 실제로 받은 날에는 이 문장을 쓰지 않습니다. 두 말이 서로를
  // 부정합니다 -- 「기준에 못 미쳐 점수순으로 갔다」와 「물이라서 먼저 권한다」.
  assert.equal(rejectionReason(recommendation({
    reasons: [
      reason('water_preference_not_applied', { activity: 'surf', value: 31.3, threshold: 40 }),
      reason('water_activity_preferred', { activity: 'swim', rival: 'relax', value: 82, threshold: 40 }),
    ],
  })), null);
});

test('cold water is the reason the sea is out, with the threshold it used', () => {
  const line = rejectionReason(recommendation({
    choice: null,
    reasons: [
      reason('water_too_cold_for_immersion', { activity: 'swim', label: '수온', value: 12, unit: '°C', threshold: 18 }),
      reason('air_below_beach_preference', { activity: 'swim', label: '기온', value: 9, unit: '°C', threshold: 21 }),
    ],
  }));
  assert.equal(line.text, '수온 12°C · 기온 9°C — 바다에 들어가기에는 낮아요(수온 18°C 아래)');
});

test('a missing measurement reads as unjudged, never as bad conditions', () => {
  const line = rejectionReason(recommendation({
    reasons: [
      reason('essential_measurement_missing', { activity: 'rafting', metric: 'river_level' }),
      reason('essential_measurement_missing', { activity: 'onsen', metric: 'bath_water_temperature' }),
    ],
  }));
  // 빠진 지표가 아니라 빠진 **활동**이 먼저 옵니다 -- 사용자가 궁금한 것은
  // «왜 온천이 아닌가» 이기 때문입니다.
  assert.match(line.text, /^래프팅 · 온천은 이곳의 하천 수위 · 시설 욕조 수온 자료가 없어/);
  assert.match(line.text, /조건이 나쁜 것과 다릅니다$/);
});

test('every tide sentence carries the disclaimer, in both directions', () => {
  const rest = { activity: 'relax', score: 71, status: 'evaluated' };
  const ahead = tideLine(recommendation({
    choice: rest,
    tide: tide(),
    reasons: [reason('tide_phase_product_rule', { activity: 'swim', minutes: 40, threshold: 60 })],
  }));
  assert.match(ahead.text, /^지금은 만조 40분 전 — /);
  assert.ok(ahead.text.endsWith(TIDE_DISCLAIMER));

  const passed = tideLine(recommendation({
    choice: rest,
    tide: tide({ phase: 'near_low', minutes_since_low: 20 }),
    reasons: [reason('tide_phase_product_rule', { activity: 'swim', minutes: -20, threshold: 60 })],
  }));
  assert.match(passed.text, /^지금은 간조 지난 지 20분 — /);
  assert.ok(passed.text.endsWith(TIDE_DISCLAIMER));

  // 물때로 미뤘는데도 바다가 그대로 뽑히면(대신 올릴 활동이 없는 날) 「바다
  // 대신」이라고 말하지 않습니다. 바로 위에서 수영을 권해 놓고 아래에서
  // 말리는 문장이 되기 때문입니다.
  const stillSea = tideLine(recommendation({
    choice: { activity: 'swim', score: 93.8, status: 'evaluated' },
    tide: tide(),
    reasons: [reason('tide_phase_product_rule', { activity: 'swim', minutes: 40, threshold: 60 })],
  }));
  assert.match(stillSea.text, /^지금은 만조 40분 전이에요\. 물때를 보고 시간을 고르세요\./);
  assert.ok(!stillSea.text.includes('바다 대신'));
  assert.ok(stillSea.text.endsWith(TIDE_DISCLAIMER));

  const rising = tideLine(recommendation({ tide: tide({ phase: 'rising' }) }));
  assert.match(rising.text, /^물이 드는 중이에요\. /);
  assert.ok(rising.text.endsWith(TIDE_DISCLAIMER));
});

test('alternatives are grouped as places to go, never as a mood', () => {
  const rec = recommendation({
    alternatives: [
      { kind: 'onsen', spot_id: 7, name: '테스트 온천', distance_km: 12.34, address: null, region: null, best_activity: null, score: null },
      { kind: 'meal', spot_id: 8, name: '테스트 카페', distance_km: null, address: null, region: null, best_activity: null, score: null },
      { kind: 'valley', spot_id: 9, name: '테스트 계곡', distance_km: 8, address: null, region: null, best_activity: 'swim', score: 71 },
    ],
  });
  const groups = alternativeGroups(rec);
  assert.deepEqual(groups.map((group) => group.kind), ['onsen', 'meal', 'valley']);
  assert.equal(groups[0].label, ALTERNATIVE_LABEL.onsen);
  assert.equal(alternativeText(rec.alternatives[0]), '테스트 온천 · 12.3km');
  // 거리가 없으면 거리 칸을 지어내지 않습니다.
  assert.equal(alternativeText(rec.alternatives[1]), '테스트 카페');
  assert.equal(alternativeText(rec.alternatives[2]), '테스트 계곡 · 8.0km · 수영 71점');
  assert.deepEqual(alternativeGroups(undefined), []);
});

test('resting remains distinct from the separate walking activity', () => {
  assert.equal(activityHeadline('relax'), '휴식');
  assert.equal(activityHeadline('relax', { beach_season: { status: 'out_of_season' } }), '휴식');
  assert.equal(activityHeadline('swim'), '수영');
  assert.equal(activityHeadline('surf'), '서핑');
});


test('water priority is disclosed as a product rule without claiming permission to enter water', () => {
  const rec = recommendation({ reasons: [reason('water_activity_preferred', { activity: 'swim', rival: 'walk', threshold: 40 })] });
  assert.match(choiceReason(rec).text, /물 활동 우선 기준/);
  assert.doesNotMatch(choiceReason(rec).text, /물에 들어갈 수/);
  assert.match(waterActivityPolicy(rec), /40점 이상/);
  assert.equal(waterActivityPolicy(recommendation()), null);
});

test('opening data stays informational for unknown, failed and out-of-season records', () => {
  for (const changes of [
    { reason_codes: ['place_season_lookup_unavailable'] },
    { beach_season: { status: 'unconfirmed', windows: [] } },
    { beach_season: { status: 'out_of_season', windows: [] } },
    { beach_season: { status: 'in_season', windows: [] } },
  ]) assert.match(beachSeasonLine(recommendation(changes)).text, /추천 계산에.*포함하지 않습니다/);
});

test('year-round beach access is separate from swimming operation and never affects ranking', () => {
  const line = beachSeasonLine(recommendation({
    beach_season: {
      status: 'unconfirmed', windows: [],
      reason_codes: ['beach_year_round_wording_is_not_an_opening_season'],
    },
  }));
  assert.equal(line.code, 'beach_year_round_wording_is_not_an_opening_season');
  assert.match(line.text, /상시 개방.*해변 방문 안내.*수영 운영 기간과는 별도/);
  assert.match(line.text, /추천 계산에 포함하지 않습니다/);
  assert.doesNotMatch(line.text, /물에 들어갈 수|수영할 수/);
});

test('a pending publication is distinct from a missing target and a failed request', () => {
  const pending = { conditions: [{ reason_codes: ['condition_projection_pending'] }] };
  assert.match(missingChoiceHeadline(undefined, false, pending).join(' '), /계산하고 있어요/);
  assert.match(missingChoiceHeadline(undefined, true, pending).join(' '), /계산하고 있습니다/);
  assert.match(missingChoiceHeadline('error', true, pending).join(' '), /불러오지 못했습니다/);
  const missing = { conditions: [{ reason_codes: ['condition_projection_unavailable_for_target'] }] };
  assert.match(missingChoiceHeadline(undefined, false, missing).join(' '), /활동이 없어요/);
});
