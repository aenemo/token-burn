/* Other providers: usage from harnesses and providers that have no column of their own.
 * Each row is labelled <harness>/<provider>/<model>[-effort] by the collector, so the harness that made
 * the request stays visible: Filament, Pi, opencode, or a harness added later. All calculations are
 * shared (stats.js). */
(function () {
  'use strict';
  var TokenBurn = window.TokenBurn = window.TokenBurn || {};
  TokenBurn.providers = TokenBurn.providers || {};

  function hsl(h, s, l) {
    s /= 100; l /= 100;
    var a = s * Math.min(l, 1 - l);
    function f(n) {
      var k = (n + h / 30) % 12;
      return Math.round(255 * (l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1))));
    }
    return [f(0), f(8), f(4)];
  }

  var palette = [];
  for (var i = 0; i < 10; i++) palette.push(hsl((340 + i * 12) % 360, 58 + (i % 3) * 8, 42 + (i % 4) * 5));

  // Appears after the named providers, and only once the collector reports usage for it.
  TokenBurn.harnessOrder = TokenBurn.harnessOrder || [];
  if (TokenBurn.harnessOrder.indexOf('other') < 0) TokenBurn.harnessOrder.push('other');

  TokenBurn.providers.other = {
    id: 'other',
    name: 'Other providers',
    mainAgentName: 'Main session',
    agentSplit: true,
    summaryTiles: true,
    cacheHitsTile: true,
    priceBasis: 'the cost each tool reported',
    valueNote: function (meta) {
      return meta.cost_reported === false ? 'Some requests report no cost, so this total may be understated.' : '';
    },
    planUnavailable: true, // no plan quota is read for these providers
    palette: palette,
    hueBase: 340,
    accent: hsl(340, 60, 44),
    tokensAvailable: function () { return true; },
    notes: function (meta) {
      var n = ['Rows here are usage whose provider has no column of its own. The label names the harness, the provider and the model (and the effort, when one was used), for example filament/jjs-ai/jjs-agent-xhigh or pi/jjs-ai/jjs-agent-high. Usage comes from each harness\'s own local files, read on this computer.'];
      if (meta.cost_reported === false) n.push('Some requests report no cost (the tools that keep their own files often record none), so they show as US$0.00. Token use is the figure to rely on.');
      return n;
    },
    subagentNotes: function () {
      return ['Subagent usage is already included in the model totals above. The subagent table lists each run separately.'];
    }
  };
})();
