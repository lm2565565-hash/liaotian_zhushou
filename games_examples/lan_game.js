/*
 * LanGame：局域网聊天助手的小游戏接口。
 *
 * 一个游戏就是一个 HTML 文件，在自己页面里用 script 标签引用同目录的 lan_game.js 即可使用。
 * 对局由开桌的人的页面（主机）负责判定，其他玩家的页面只负责显示和上报操作。
 *
 *   LanGame.role            'host' | 'player' | 'spectator'
 *   LanGame.seat            自己的座位号（主机是 0，旁观者是 null）
 *   LanGame.players         按座位排列的名字数组，空位是 null
 *   LanGame.aiSeats         由 AI 控制的座位号
 *   LanGame.isAI(seat)
 *   LanGame.nameOf(seat)
 *   LanGame.occupiedSeats()
 *   LanGame.onInit(fn)                 fn(initMessage)   页面就绪后调用一次
 *   LanGame.onData(fn)                 fn(data, fromSeat) 收到别的座位发来的数据
 *   LanGame.on('player_join', fn)      fn({seat, name, ai})   中途有人加入（主机应向新玩家同步当前状态）
 *   LanGame.on('player_leave', fn)     fn({seat})              有人离开
 *   LanGame.on('end', fn)              fn(results)             对局结束
 *
 *   主机专用：
 *     LanGame.broadcast(data)          发给所有玩家和旁观者
 *     LanGame.sendTo(seats, data)      只发给指定座位
 *     LanGame.requestAI(system, user)  返回 Promise<string>，请 AI 给出下一步
 *     LanGame.finish(results)          结束对局：{scores: {座位: 分数}, winners: [座位]}
 *   玩家专用：
 *     LanGame.sendHost(data)           把自己的操作交给主机
 *
 * 直接用浏览器打开游戏文件时是预览模式：自己是主机，只有一个玩家，不能使用 AI。
 */
(function () {
  if (window.LanGame) return;

  var IN_CLIENT = !!window.__lanInClient;
  var state = { ready: false, role: null, seat: null, players: [], aiSeats: [], options: {} };
  var initMessage = null;
  var handlers = { init: [], data: [], player_join: [], player_leave: [], end: [] };
  var aiPending = {};
  var aiSeq = 0;

  function emit(name, args) {
    (handlers[name] || []).slice().forEach(function (fn) {
      try { fn.apply(null, args); } catch (e) { console.error('LanGame 回调出错：', e); }
    });
  }

  function toApp(obj) {
    if (IN_CLIENT) console.log('__LAN__' + JSON.stringify(obj));
  }

  window.__lanDispatch = function (msg) {
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'init') {
      state.ready = true;
      state.role = msg.role;
      state.seat = (msg.seat === undefined ? null : msg.seat);
      state.players = msg.players || [];
      state.aiSeats = msg.aiSeats || [];
      state.options = msg.options || {};
      initMessage = msg;
      emit('init', [msg]);
    } else if (msg.type === 'data') {
      emit('data', [msg.data, msg.from]);
    } else if (msg.type === 'join') {
      state.players[msg.seat] = msg.name;
      if (msg.ai && state.aiSeats.indexOf(msg.seat) < 0) state.aiSeats.push(msg.seat);
      emit('player_join', [{ seat: msg.seat, name: msg.name, ai: !!msg.ai }]);
    } else if (msg.type === 'leave') {
      state.players[msg.seat] = null;
      emit('player_leave', [{ seat: msg.seat }]);
    } else if (msg.type === 'end') {
      emit('end', [msg.results || {}]);
    } else if (msg.type === 'ai_result') {
      var pending = aiPending[msg.id];
      delete aiPending[msg.id];
      if (!pending) return;
      if (msg.ok) pending.resolve(String(msg.text));
      else pending.reject(new Error(msg.error || 'AI 请求失败'));
    }
  };

  window.LanGame = {
    get role() { return state.role; },
    get seat() { return state.seat; },
    get players() { return state.players; },
    get aiSeats() { return state.aiSeats; },
    get options() { return state.options; },

    onInit: function (fn) {
      if (state.ready) fn(initMessage);
      else handlers.init.push(fn);
      return this;
    },
    onData: function (fn) { handlers.data.push(fn); return this; },
    on: function (name, fn) {
      if (handlers[name]) handlers[name].push(fn);
      return this;
    },

    isAI: function (seat) { return state.aiSeats.indexOf(seat) >= 0; },
    nameOf: function (seat) { return state.players[seat] || null; },
    occupiedSeats: function () {
      var seats = [];
      for (var i = 0; i < state.players.length; i++) if (state.players[i]) seats.push(i);
      return seats;
    },

    broadcast: function (data) { toApp({ type: 'msg', to: 'all', data: data }); },
    sendTo: function (seats, data) {
      toApp({ type: 'msg', to: Array.isArray(seats) ? seats : [seats], data: data });
    },
    sendHost: function (data) { toApp({ type: 'msg', to: 'host', data: data }); },

    requestAI: function (system, user) {
      var id = ++aiSeq;
      return new Promise(function (resolve, reject) {
        if (!IN_CLIENT) { reject(new Error('浏览器预览模式下不能使用 AI')); return; }
        aiPending[id] = { resolve: resolve, reject: reject };
        toApp({ type: 'ai', id: id, system: String(system || ''), prompt: String(user || '') });
        setTimeout(function () {
          if (aiPending[id]) { delete aiPending[id]; reject(new Error('AI 响应超时')); }
        }, 90000);
      });
    },

    finish: function (results) { toApp({ type: 'finish', results: results || {} }); }
  };

  if (!IN_CLIENT) {
    var preview = function () {
      window.__lanDispatch({ type: 'init', role: 'host', seat: 0, players: ['我'], aiSeats: [], options: { preview: true } });
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', preview);
    else preview();
  }
})();
