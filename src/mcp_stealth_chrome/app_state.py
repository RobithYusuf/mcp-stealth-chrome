"""app_state: reading the state a single-page app keeps behind an element.

React keeps its fibers on the DOM nodes it renders (`__reactFiber$<id>`, every build), Vue 3 the
component instance on them (`__vueParentComponent`, development builds only) or, in every build,
the mounted vnode tree on the container (`_vnode`), Vue 2 the instance on a component's root
element (`__vue__`, every build). The script here walks them from an element up through its
components (or down from a root when the element is the app's container) and lists the large
arrays, objects and strings it finds, each with a path that a second call reads in full.

Reading only. No setter, hook, render function, method or computed value of the page is called.
A property is read from its own descriptor and an accessor is shown as "[getter, not called]",
except the accessors of Vue 2's own reactivity; Vue 3's reactive objects are read from their raw
target and a ref from its stored value. The script runs in the page's own world (the expando
properties above are invisible to an isolated world), once, and leaves nothing behind.

A page's state often holds credentials (a store with the auth token), and tool output lands in
the transcript: values are hidden by the key names on the way to them, as the capture tools do
(helpers.mask_json_value).
"""
from __future__ import annotations

import json
import re
from typing import Any

from .helpers import mask_json_value

# A path: "<framework>:<component>" then keys. react:2.hooks[3].renderedWords[0] is the third
# component up from the element (0 is the nearest), its fourth hook, a key and an item.
_ANCHOR = re.compile(r"^(react|vue3|vue2):(\d+|store|pinia)(.*)$", re.DOTALL)
_TOKEN = re.compile(r"\.([A-Za-z_$][\w$]*)|\[(\d+)\]|\[(\"(?:[^\"\\]|\\.)*\")\]")

APP_STATE_JS = r"""
function() {
  const O = __OPTIONS__;
  const start = this;
  const notes = [];
  const note = (s) => { if (notes.length < 12 && notes.indexOf(s) === -1) notes.push(s); };
  const ownKeysRaw = (o) => { try { return Object.keys(o); } catch (e) { return []; } };
  const tag = (el) => {
    if (!el || el.nodeType !== 1) return String(el && el.nodeName || el);
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id;
    else if (typeof el.className === 'string' && el.className.trim())
      s += '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.');
    return s;
  };

  // ---- finding the framework ------------------------------------------------------------
  const reactKey = (n) => ownKeysRaw(n).find(k => k.startsWith('__reactFiber$') || k.startsWith('__reactInternalInstance$'));
  const reactContainerKey = (n) => ownKeysRaw(n).find(k => k.startsWith('__reactContainer$'));
  const kindOf = (n) => {
    if (n.nodeType !== 1) return null;
    if (reactKey(n)) return 'react';
    if (n.__vueParentComponent || n.__vue_app__) return 'vue3';
    if (n._vnode && n._vnode.__v_isVNode) return 'vue3';
    if (n.__vue__) return 'vue2';
    if (reactContainerKey(n)) return 'react';
    return null;
  };
  let host = null, fw = null, how = '';
  for (let n = start; n && n.nodeType === 1; n = n.parentElement) {
    const k = kindOf(n);
    if (k) { host = n; fw = k; how = n === start ? 'on the element' : 'on an ancestor, ' + tag(n); break; }
  }
  if (!fw) {
    const all = start.querySelectorAll('*');
    for (let i = 0; i < all.length && i < 400; i++) {
      const k = kindOf(all[i]);
      if (k) { host = all[i]; fw = k; how = 'below the element, ' + tag(all[i]); break; }
    }
  }
  const markers = [];
  {
    const els = [start].concat(Array.prototype.slice.call(start.querySelectorAll('*'), 0, 400));
    for (const n of els) {
      if (n.nodeType !== 1) continue;
      if (!markers.some(m => m.name === 'angular') && (n.getAttribute('ng-version') || n.__ngContext__ !== undefined))
        markers.push({name: 'angular', on: tag(n)});
      if (!markers.some(m => m.name === 'svelte') && (n.__svelte_meta || ownKeysRaw(n).some(k => k === '__svelte') ||
          (typeof n.className === 'string' && /(^|\s)svelte-[a-z0-9]+/.test(n.className))))
        markers.push({name: 'svelte', on: tag(n)});
      if (!markers.some(m => m.name === 'preact') && (n._prevVNode || n._preactattr_ || n.__preactattr_))
        markers.push({name: 'preact', on: tag(n)});
    }
  }

  // ---- reading values without running page code -------------------------------------------
  const isNode = (v) => typeof Node !== 'undefined' && v instanceof Node;
  const isRef = (v) => !!(v && typeof v === 'object' && v.__v_isRef === true);
  const hasOwn = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  // Vue 3's reactive and readonly proxies hand out their raw target; reading through the proxy
  // would unwrap refs, and a computed ref runs its getter when unwrapped.
  const rawOf = (o) => {
    if (o && typeof o === 'object') {
      try { if ((o.__v_isReactive === true || o.__v_isReadonly === true) && o.__v_raw) return o.__v_raw; } catch (e) {}
    }
    return o;
  };
  const unref = (v) => {
    if (!isRef(v)) return v;
    if (hasOwn(v, '_rawValue')) return v._value;          // a plain or shallow ref
    if (hasOwn(v, '_object') && hasOwn(v, '_key')) return rawRead(v._object, v._key);   // toRef
    return '[computed, not evaluated]';
  };
  const rawRead = (o, k) => {
    o = rawOf(o);
    let d;
    try { d = Object.getOwnPropertyDescriptor(o, k); } catch (e) { return '[unreadable]'; }
    if (!d) return undefined;
    if ('value' in d) return unref(d.value);
    // Vue 2 reactive properties are accessors that only read; any other getter is page code.
    if (o && o.__ob__ && d.get) { try { return d.get.call(o); } catch (e) { return '[unreadable]'; } }
    return {__getter: true};
  };
  const read = rawRead;
  const keysOf = (o) => ownKeysRaw(rawOf(o));
  const isFiber = (v) => v && typeof v === 'object' && 'stateNode' in v && 'return' in v && 'tag' in v;
  const skipValue = (v) => typeof v === 'function' || typeof v === 'symbol' || isNode(v) || isFiber(v) ||
    (v && typeof v === 'object' && (v.$$typeof || v.__v_isVNode || v === window || v === document));
  const className = (v) => { try { return Object.prototype.toString.call(v).slice(8, -1); } catch (e) { return 'Object'; } };
  const isPlain = (v) => { if (!v || typeof v !== 'object') return false; const c = className(v); return c === 'Object' || c === 'Module'; };
  const hiddenKey = (v, k) => k.slice(0, 2) === '__' || (k[0] === '_' && !!(v && v.__ob__)) || k === 'children';
  const sizeOf = (v) => {
    if (typeof v === 'string') return v.length;
    if (Array.isArray(v)) return v.length;
    if (v instanceof Map || v instanceof Set) return v.size;
    if (isPlain(v)) return keysOf(v).filter(k => !hiddenKey(v, k)).length;
    return 0;
  };
  const isGetter = (v) => v && typeof v === 'object' && v.__getter === true;
  // A short, JSON-shaped look at a value: the same keys, so the masking by key name still applies.
  const pv = (v, d) => {
    v = unref(v);
    if (v === null || v === undefined) return v === undefined ? '[undefined]' : null;
    if (typeof v === 'string') return v.length > 40 ? v.slice(0, 40) + '...' : v;
    if (typeof v === 'number' || typeof v === 'boolean') return v;
    if (typeof v === 'bigint') return String(v) + 'n';
    if (typeof v === 'function') return '[function]';
    if (isGetter(v)) return '[getter, not called]';
    if (isNode(v)) return '[' + tag(v) + ']';
    v = rawOf(v);
    if (Array.isArray(v)) {
      if (d > 0) return '[Array(' + v.length + ')]';
      const out = []; for (let i = 0; i < Math.min(v.length, 3); i++) out.push(pv(read(v, i), 1));
      if (v.length > 3) out.push('... +' + (v.length - 3) + ' more');
      return out;
    }
    if (v instanceof Map) return '[Map(' + v.size + ')]';
    if (v instanceof Set) return '[Set(' + v.size + ')]';
    if (isPlain(v)) {
      const ks = keysOf(v).filter(k => !hiddenKey(v, k));
      if (d > 0) return '{' + ks.length + ' keys}';
      const out = {}; ks.slice(0, 4).forEach(k => { out[k] = pv(read(v, k), 1); });
      if (ks.length > 4) out['...'] = '+' + (ks.length - 4) + ' keys';
      return out;
    }
    return '[' + className(v) + ']';
  };
  const text = (v) => { try { return JSON.stringify(pv(v, 0)); } catch (e) { return '[?]'; } };
  const segment = (k) => typeof k === 'number' ? '[' + k + ']'
    : /^[A-Za-z_$][\w$]*$/.test(k) ? '.' + k : '[' + JSON.stringify(k) + ']';

  // ---- the components, nearest first --------------------------------------------------------
  const comps = [];   // {name, kind, roots: {rootName: value}}
  const nameOf = (t) => !t ? '' : (t.displayName || t.name || (t.render && (t.render.displayName || t.render.name)) ||
    (t.type && (t.type.displayName || t.type.name)) || '');
  const reactOf = (f) => {
    const tg = f.tag;
    if (tg === 0 || tg === 1 || tg === 2 || tg === 11 || tg === 15) {
      const roots = {props: f.memoizedProps};
      if (tg === 1) {
        roots.state = f.stateNode && f.stateNode.state;
      } else {
        const hooks = [], kinds = [];
        let h = f.memoizedState, guard = 0;
        while (h && typeof h === 'object' && guard++ < 200) {
          const v = h.memoizedState;
          let hk = 'state';
          if (h.queue) hk = 'state';
          else if (v && typeof v === 'object' && 'create' in v && 'deps' in v) hk = 'effect';
          else if (Array.isArray(v) && v.length === 2 && (v[1] === null || Array.isArray(v[1]))) hk = 'memo';
          else if (v && typeof v === 'object' && Object.keys(v).length === 1 && 'current' in v) hk = 'ref';
          hooks.push(hk === 'effect' ? '[effect]' : v);
          kinds.push(hk);
          h = h.next;
        }
        roots.hooks = hooks; roots.__hook_kinds = kinds;
      }
      return {name: nameOf(f.type) || '(anonymous)', kind: tg === 1 ? 'class' : 'function', roots: roots};
    }
    if (tg === 10) {
      const t = f.type, ctx = t && (t._context || t);
      return {name: ((ctx && ctx.displayName) || 'Context') + '.Provider', kind: 'provider',
              roots: {value: f.memoizedProps && f.memoizedProps.value}};
    }
    return null;
  };
  const reactComponents = () => {
    let fiber = null;
    for (let n = host; n && n.nodeType === 1 && !fiber; n = n.parentElement) {
      const k = reactKey(n);
      if (k) fiber = n[k];
    }
    if (fiber) {
      note('fibers: ' + ('_debugOwner' in fiber
        ? 'React development build, component names are real'
        : 'React production build, component names are minified to short letters; use the props and paths'));
      // A node keeps the fiber it was last rendered with, which an update may have replaced by its
      // alternate: the chain is walked down from the root's current fiber to the committed ones.
      const chain = [];
      for (let f = fiber; f && chain.length < 4000; f = f.return) chain.push(f);
      const top = chain[chain.length - 1];
      let parent = (top.stateNode && top.stateNode.current) || top;
      const current = [parent];
      for (let i = chain.length - 2; i >= 0; i--) {
        let pick = chain[i];
        for (let c = parent.child; c; c = c.sibling) if (c === chain[i] || c === chain[i].alternate) { pick = c; break; }
        current.unshift(pick); parent = pick;
      }
      for (let i = 0; i < current.length && comps.length < O.up; i++) {
        const c = reactOf(current[i]); if (c) comps.push(c);
      }
      return;
    }
    const k = reactContainerKey(host);
    const rootFiber = k ? host[k] : null;
    const root = rootFiber && ((rootFiber.stateNode && rootFiber.stateNode.current) || rootFiber);
    if (!root) return;
    note('the element is the React root: components are listed from the root downwards, not up from the element');
    const queue = [root.child];
    for (let i = 0; i < queue.length && comps.length < O.up && i < 6000; i++) {
      for (let f = queue[i]; f; f = f.sibling) {
        const c = reactOf(f); if (c) comps.push(c);
        if (f.child) queue.push(f.child);
      }
    }
  };
  const vue3Components = () => {
    const out = [];
    let inst = null;
    for (let n = host; n && n.nodeType === 1 && !inst; n = n.parentElement) inst = n.__vueParentComponent || null;
    const container = (() => { for (let n = host; n && n.nodeType === 1; n = n.parentElement) if (n._vnode && n._vnode.__v_isVNode) return n; return null; })();
    const add = (c) => out.push({name: nameOf(c.type) || (c.type && c.type.__name) || '(anonymous)', kind: 'component',
                                 roots: {props: c.props, setup: c.setupState, data: c.data}});
    if (inst) {
      note('Vue 3 development build: read through __vueParentComponent');
      for (let c = inst, n = 0; c && out.length < O.up && n < 400; c = c.parent, n++) add(c);
    } else if (container) {
      // A production build sets no __vueParentComponent; the mounted vnode tree is on the container.
      const target = start;
      const chain = [];
      const visit = (vnode, depth) => {
        if (!vnode || depth > 600) return false;
        const c = vnode.component;
        let hit = false;
        const sub = c ? c.subTree : null;
        if (sub) hit = visit(sub, depth + 1);
        else {
          if (Array.isArray(vnode.children)) for (const ch of vnode.children) if (ch && ch.__v_isVNode && visit(ch, depth + 1)) hit = true;
          if (vnode.suspense && vnode.suspense.activeBranch && visit(vnode.suspense.activeBranch, depth + 1)) hit = true;
        }
        if (c) {
          const el = sub && sub.el;
          if (hit || (el && el.nodeType === 1 && (el === target || el.contains(target)))) { chain.push(c); return true; }
          return false;
        }
        return hit || (vnode.el === target);
      };
      const rootVnode = container._vnode;
      const underRoot = target !== container && container.contains(target);
      if (underRoot) {
        visit(rootVnode, 0);
        for (const c of chain) { if (out.length >= O.up) break; add(c); }
        if (out.length) note('Vue 3 production build: found through the mounted vnode tree (this build sets no __vueParentComponent)');
        else note('Vue 3 was found, but no component renders this element');
      } else {
        // The element is the container or holds it: list the components from the root downwards.
        const queue = [rootVnode], seenV = new Set();
        for (let i = 0; i < queue.length && out.length < O.up && i < 6000; i++) {
          const vnode = queue[i];
          if (!vnode || seenV.has(vnode)) continue;
          seenV.add(vnode);
          if (vnode.component) { add(vnode.component); queue.push(vnode.component.subTree); }
          else if (Array.isArray(vnode.children)) for (const ch of vnode.children) if (ch && ch.__v_isVNode) queue.push(ch);
        }
        note('the element is the Vue app\'s container: components are listed from the root downwards, not up from the element');
        if (out.length) note('Vue 3 production build: found through the mounted vnode tree');
      }
      inst = chain[0] || null;
    }
    const first = inst || (container && container._vnode && container._vnode.component);
    const gp = first && first.appContext && first.appContext.config && first.appContext.config.globalProperties;
    const pinia = gp && gp.$pinia;
    if (pinia && pinia.state && pinia.state.value) out.push({name: 'pinia', kind: 'pinia', roots: {state: pinia.state.value}, anchor: 'pinia'});
    const vuex = gp && gp.$store;
    if (vuex && vuex.state) out.push({name: 'vuex store', kind: 'store', roots: {state: vuex.state}, anchor: 'store'});
    if (out.length && !out.some(c => c.roots && c.roots.setup && keysOf(c.roots.setup).length))
      note('no component shows setup state: a <script setup> component compiled for production keeps its refs inside the render function, where no page script can read them');
    return out;
  };
  const vue2Components = () => {
    const out = [];
    let vm = null;
    for (let n = host; n && n.nodeType === 1 && !vm; n = n.parentElement) vm = n.__vue__ || null;
    for (let c = vm, n = 0; c && out.length < O.up && n < 400; c = c.$parent, n++) {
      const nm = (c.$options && (c.$options.name || c.$options._componentTag)) || '(anonymous)';
      out.push({name: nm, kind: 'component', roots: {props: c._props, data: c._data}});
    }
    const store = vm && vm.$store;
    if (store && store.state) out.push({name: 'vuex store', kind: 'store', roots: {state: store.state}, anchor: 'store'});
    return out;
  };
  if (fw === 'react') reactComponents();
  else if (fw === 'vue3') vue3Components().forEach(c => comps.push(c));
  else if (fw === 'vue2') vue2Components().forEach(c => comps.push(c));
  comps.forEach((c, i) => { c.anchor = fw + ':' + (c.anchor || i); });

  // ---- one path, read in full ---------------------------------------------------------------
  if (O.path) {
    const m = /^(react|vue3|vue2):(\d+|store|pinia)([\s\S]*)$/.exec(O.path);
    if (!m) return JSON.stringify({error: 'bad path'});
    if (!fw) return JSON.stringify({error: 'no framework found here', framework: null});
    const comp = comps.find(c => c.anchor === m[1] + ':' + m[2]);
    if (!comp) return JSON.stringify({error: 'no such component here', anchors: comps.map(c => c.anchor), framework: fw});
    const toks = [];
    const re = /\.([A-Za-z_$][\w$]*)|\[(\d+)\]|\[("(?:[^"\\]|\\.)*")\]/g;
    const rest = m[3];
    let last = 0, mm;
    while ((mm = re.exec(rest)) !== null) {
      if (mm.index !== last) break;
      last = re.lastIndex;
      toks.push(mm[1] !== undefined ? mm[1] : mm[2] !== undefined ? Number(mm[2]) : JSON.parse(mm[3]));
    }
    if (last !== rest.length) return JSON.stringify({error: 'cannot read the path after: ' + rest.slice(0, last)});
    if (!toks.length) return JSON.stringify({error: 'the path names a component, not a value: add one of its roots',
      roots: ownKeysRaw(comp.roots).filter(k => k.slice(0, 2) !== '__')});
    let cur = comp.roots, trail = '';
    for (const t of toks) {
      cur = unref(cur);
      if (cur === null || cur === undefined || (typeof cur !== 'object' && typeof cur !== 'function') || isGetter(cur)) {
        return JSON.stringify({error: 'nothing at ' + (trail || '(root)') + ': it holds ' + text(cur), at: trail});
      }
      if (cur instanceof Map && typeof t === 'string') { cur = cur.get(t); trail += segment(t); continue; }
      const raw = rawOf(cur);
      const has = (typeof t === 'number' && Array.isArray(raw)) ? t < raw.length : hasOwn(raw, t);
      if (!has) {
        const ks = keysOf(cur).filter(k => !hiddenKey(raw, k)).slice(0, 30);
        return JSON.stringify({error: 'no key ' + JSON.stringify(t) + ' at ' + (trail || '(root)'), at: trail,
                               keys: Array.isArray(raw) ? ('an array of ' + raw.length) : ks});
      }
      cur = read(cur, t); trail += segment(t);
    }
    cur = unref(cur);
    let budget = O.max_chars, cutBudget = false;
    const trunc = [];
    const seen = new WeakMap();
    const ser = (v0, depth, p) => {
      let v = unref(v0);
      if (budget <= 0) { cutBudget = true; return '[cut: max_chars]'; }
      if (v === null) { budget -= 4; return null; }
      if (v === undefined) { budget -= 4; return '[undefined]'; }
      const t = typeof v;
      if (t === 'string') {
        let s = v;
        if (s.length > O.str_max) { trunc.push({at: p, kind: 'string', shown: O.str_max, length: s.length}); s = s.slice(0, O.str_max) + '... [+' + (v.length - O.str_max) + ' chars]'; }
        budget -= s.length + 2; return s;
      }
      if (t === 'number') { budget -= 8; return Number.isFinite(v) ? v : String(v); }
      if (t === 'boolean') { budget -= 5; return v; }
      if (t === 'bigint') { budget -= 8; return String(v) + 'n'; }
      if (t === 'symbol') return '[symbol]';
      if (t === 'function') return '[function ' + (v.name || '') + ']';
      if (isGetter(v)) return '[getter, not called]';
      if (isNode(v)) return '[' + tag(v) + ']';
      if (isFiber(v) || v.$$typeof || v.__v_isVNode) return '[' + (v.$$typeof ? 'React element' : v.__v_isVNode ? 'Vue vnode' : 'React fiber') + ']';
      v = rawOf(v);
      if (seen.has(v)) return '[circular: ' + seen.get(v) + ']';
      if (depth >= O.depth) { trunc.push({at: p, kind: 'depth', summary: text(v)}); return text(v); }
      seen.set(v, p || '(root)');
      let out;
      if (Array.isArray(v)) {
        const n = Math.min(v.length, O.limit);
        if (v.length > n) trunc.push({at: p, kind: 'array', shown: n, length: v.length});
        out = [];
        for (let i = 0; i < n; i++) out.push(ser(read(v, i), depth + 1, p + '[' + i + ']'));
      } else if (v instanceof Map) {
        const o = {}; let i = 0;
        for (const [k, val] of v) { if (i++ >= O.limit) { trunc.push({at: p, kind: 'map', shown: O.limit, length: v.size}); break; } o[String(k)] = ser(val, depth + 1, p + '[' + JSON.stringify(String(k)) + ']'); }
        out = {'[Map]': o};
      } else if (v instanceof Set) {
        const a = []; let i = 0;
        for (const val of v) { if (i++ >= O.limit) { trunc.push({at: p, kind: 'set', shown: O.limit, length: v.size}); break; } a.push(ser(val, depth + 1, p + '[' + (i - 1) + ']')); }
        out = {'[Set]': a};
      } else if (v instanceof Date) {
        out = isNaN(v) ? '[invalid date]' : v.toISOString();
      } else if (isPlain(v)) {
        const ks = keysOf(v).filter(k => !hiddenKey(v, k));
        const n = Math.min(ks.length, O.limit);
        if (ks.length > n) trunc.push({at: p, kind: 'object', shown: n, length: ks.length});
        out = {};
        for (let i = 0; i < n; i++) { budget -= ks[i].length + 4; out[ks[i]] = ser(read(v, ks[i]), depth + 1, p + segment(ks[i])); }
      } else {
        out = '[' + className(v) + ']';
      }
      seen.delete(v);
      return out;
    };
    const value = ser(cur, 0, trail);
    const rc = rawOf(cur);
    const typeName = Array.isArray(rc) ? 'array' : rc instanceof Map ? 'Map' : rc instanceof Set ? 'Set' : rc === null ? 'null' : typeof rc === 'object' ? 'object' : typeof rc;
    return JSON.stringify({framework: fw, path: O.path, type: typeName, size: sizeOf(rc) || undefined, value: value,
                           truncated: trunc.slice(0, 20), truncated_total: trunc.length, cut_by_max_chars: cutBudget, notes: notes});
  }

  // ---- the overview: components and the large values in them ---------------------------------
  const large = [];
  let visited = 0;
  const found = new WeakSet();
  const scan = (v0, p, depth) => {
    if (visited++ > O.budget) return;
    let v = unref(v0);
    if (v === null || v === undefined || isGetter(v) || skipValue(v)) return;
    if (typeof v === 'string') { if (v.length >= O.min_string) large.push({path: p, kind: 'string', size: v.length, preview: pv(v, 0)}); return; }
    if (typeof v !== 'object') return;
    v = rawOf(v);
    if (found.has(v)) return;
    found.add(v);
    const container = Array.isArray(v) || v instanceof Map || v instanceof Set || isPlain(v);
    const n = container ? sizeOf(v) : 0;
    const big = container && n >= O.min_size;
    if (big) large.push({path: p, kind: Array.isArray(v) ? 'array' : v instanceof Map ? 'Map' : v instanceof Set ? 'Set' : 'object', size: n, preview: pv(v, 0)});
    if (depth >= O.scan_depth) return;
    if (Array.isArray(v)) {
      if (big) { if (v.length) scan(read(v, 0), p + '[0]', depth + 1); return; }   // the first item shows what the rest are
      for (let i = 0; i < v.length && i < 50; i++) scan(read(v, i), p + '[' + i + ']', depth + 1);
    } else if (isPlain(v)) {
      const ks = keysOf(v).filter(k => !hiddenKey(v, k));
      for (let i = 0; i < ks.length && i < 200; i++) scan(read(v, ks[i]), p + segment(ks[i]), depth + 1);
    }
  };
  const compList = comps.map(c => {
    const keys = {};
    for (const r of ownKeysRaw(c.roots)) {
      if (r === '__hook_kinds') continue;
      const v = rawOf(unref(c.roots[r]));
      if (r === 'hooks') keys.hooks = c.roots.__hook_kinds.slice(0, 60);
      else if (v && typeof v === 'object') keys[r] = keysOf(v).filter(k => !hiddenKey(v, k)).slice(0, 25);
    }
    return {anchor: c.anchor, name: c.name, kind: c.kind, keys: keys};
  });
  for (const c of comps) {
    for (const r of ownKeysRaw(c.roots)) {
      if (r === '__hook_kinds') continue;
      const v = c.roots[r];
      if (r === 'hooks') v.forEach((h, i) => scan(h, c.anchor + '.hooks[' + i + ']', 0));
      else scan(v, c.anchor + '.' + r, 0);
    }
  }
  const frameworks = fw ? [{name: fw, found_on: tag(host), how: how}] : [];
  return JSON.stringify({frameworks: frameworks, other_frameworks_seen: markers, components: compList,
                         large: large.slice(0, O.max_items), large_total: large.length, notes: notes,
                         scan_limited: visited > O.budget});
}
"""

DEFAULTS = {"up": 30, "budget": 30000, "min_string": 300, "scan_depth": 5, "max_items": 40, "str_max": 2000}


def script(options: dict) -> str:
    """The script with its options written in (JSON, so nothing in them can end the source)."""
    return APP_STATE_JS.replace("__OPTIONS__", json.dumps({**DEFAULTS, **options}))


def path_keys(path: str) -> list[str]:
    """The key names a path goes through, for deciding what is secret on the way to a value."""
    match = _ANCHOR.match(path or "")
    if not match:
        return []
    keys: list[str] = []
    for token in _TOKEN.finditer(match.group(3)):
        if token.group(1) is not None:
            keys.append(token.group(1))
        elif token.group(2) is not None:
            keys.append(token.group(2))
        else:
            try:
                keys.append(json.loads(token.group(3)))
            except ValueError:
                keys.append(token.group(3))
    return keys


def mask_at(keys: list[str], value: Any, *, own_keys_only: bool) -> Any:
    """`value` as it would read in a document that holds it under these keys: a value under a
    secret-named key anywhere on the way is hidden whole, and secret-named keys inside it hide
    theirs."""
    wrapped: Any = value
    for key in reversed(keys):
        wrapped = {str(key): wrapped}
    masked = mask_json_value(wrapped, own_keys_only=own_keys_only)
    for key in keys:
        masked = masked[str(key)]
    return masked


def preview_text(preview: Any) -> str:
    text = json.dumps(preview, ensure_ascii=False, separators=(",", ":"), default=str)
    return text if len(text) <= 220 else text[:217] + "..."


def mask_overview(report: dict, reveal: str) -> dict:
    """Each large value's preview, masked by its path; text at last."""
    own = reveal == "body"
    for item in report.get("large") or []:
        keys = path_keys(item.get("path", ""))
        if reveal == "all":
            item["preview"] = preview_text(item.get("preview"))
            continue
        masked = mask_at(keys, item.get("preview"), own_keys_only=own)
        hidden = masked != item.get("preview")
        item["preview"] = preview_text(masked)
        if hidden:
            item["hidden"] = ("values under secret-named keys are hidden; reveal_values=True shows them "
                              "(they land in the transcript)")
    return report


def mask_read(report: dict, path: str, reveal: str) -> dict:
    """A path read with credentials hidden by the key names on the way and inside."""
    if reveal == "all" or "value" not in report:
        return report
    before = report["value"]
    report["value"] = mask_at(path_keys(path), before, own_keys_only=reveal == "body")
    if report["value"] != before:
        report["hidden"] = ("values under secret-named keys are hidden; reveal_values=True shows them "
                            "(they land in the transcript)")
    return report


def no_framework_text(report: dict, where: str) -> str:
    """Why nothing was read, in plain words."""
    seen = report.get("other_frameworks_seen") or []
    parts = [f"No React, Vue 2 or Vue 3 was found on {where}, its ancestors or the 400 elements below it."]
    if seen:
        names = ", ".join(sorted({m["name"] for m in seen}))
        parts.append(f"Markers of {names} are present, but app_state does not read them: no read-only "
                     "script can reach a component's state from the page in those frameworks.")
    parts.append("The page can still hold state: a framework that keeps it in a module scope, a store in a "
                 "closure, a Vue 3 production build whose vnode tree is not on a container. Try another "
                 "element (the one a component renders), evaluate for a global, or network_get for what "
                 "the page fetched. This is not proof that nothing is there.")
    return " ".join(parts)


def bad_numbers(depth: Any, limit: Any, max_chars: Any, min_size: Any) -> str | None:
    """Why these numbers are refused, or None."""
    for name, value, low, high in (("depth", depth, 1, 12), ("limit", limit, 1, 10000),
                                   ("max_chars", max_chars, 200, 200000), ("min_size", min_size, 1, 100000)):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            return f"{name} must be a whole number from {low} to {high}, got {value!r}"
    return None
