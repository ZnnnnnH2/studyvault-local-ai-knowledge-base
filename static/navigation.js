/* A message link is local to the personal database which assigned its numeric ID. */
(() => {
  let navigationSequence = 0, restoredHash = null, pendingStartupNavigation = false;
  history.scrollRestoration = 'manual';
  function controls(view) {
    return {library:window.savedSearches,knowledge:window.knowledge, vocab:window.vocabulary, ask:window.studyShare,
      group:window.studyShare, data:window.importHistory, prep:window.learningLab,
      compare:window.learningLab, stats:window.learningLab, overview:window.overviewPage, review:window.reviewPage}[view];
  }
  function hashFor(view, conversation, message, path = null) {
    if (view !== 'library' || !conversation) return '#' + view;
    return '#library/' + conversation + (message ? '/' + message : '') + (path ? '?path='+Number(path) : '');
  }
  function readHash() {
    const [locationPart, query] = location.hash.slice(1).split('?');
    const bits = locationPart.split('/');
    const view = bits[0];
    if (!Object.hasOwn(VIEWS, view)) return null;
    if (bits.length === 1) return {view};
    if (view !== 'library' || bits.length > 3 ||
        !bits.slice(1).every(v => /^[1-9]\d*$/.test(v) && Number.isSafeInteger(Number(v)))) return null;
    const path = new URLSearchParams(query).get('path');
    if (path && (!/^[1-9]\d*$/.test(path) || !Number.isSafeInteger(Number(path)))) return null;
    return {view, conversation_id:Number(bits[1]), message_id: Number(bits[2]) || null, path_message_id:Number(path)||null};
  }
  function filters() {
    return {q: $('#query').value, search_mode: $('#search-mode').value,
      course_id: Number($('#course-filter').value) || null, source_id: Number($('#source-filter').value) || null,
      point_id: Number($('#point-filter').value) || null, tag_id:Number($('#tag-filter').value)||null, annotation_status: $('#annotation-filter').value,
      review_status: $('#review-filter').value, favorites_only: $('#favorites-only').checked, offset:state.offset};
  }
  async function setFilters(saved = {}) {
    $('#query').value = saved.q || '';
    $('#search-mode').value = saved.search_mode === 'hybrid' ? 'hybrid' : 'keyword';
    $('#course-filter').value = saved.course_id || '';
    $('#source-filter').value = saved.source_id || '';
    $('#annotation-filter').value = saved.annotation_status || '';
    $('#review-filter').value = saved.review_status || '';
    $('#favorites-only').checked = Boolean(saved.favorites_only);
    state.offset = Number.isInteger(saved.offset) ? Math.max(0, saved.offset) : 0;
    await Promise.all([loadPointOptions(),window.libraryTagFilter?.set(saved.tag_id)]);
    $('#point-filter').value = saved.point_id || '';
  }
  function rememberFilters() {
    if (window.studyReady && readHash()?.view === 'library') {
      history.replaceState({...history.state,library:filters()}, '');
    }
  }
  function visit(view, conversation, message, replace = false, path = null) {
    if (!window.studyReady) return;
    const hash = hashFor(view, conversation, message, path);
    if (location.hash === hash) { rememberFilters(); return; }
    const previous = readHash()?.view;
    if (previous && previous === state.view) {
      const context = controls(previous)?.captureViewState?.(previous);
      history.replaceState({...history.state,library:filters(),viewContext:context,scrollY:scrollY}, '');
    }
    const next = {library:filters()};
    if (view === 'library' && conversation && previous && previous !== 'library') {
      next.returnView = previous; next.sourceSteps=1;
    } else if (view === 'library' && Number(conversation) === readHash()?.conversation_id && history.state?.returnView) {
      next.returnView=history.state.returnView; next.sourceSteps=(history.state.sourceSteps || 1)+(replace ? 0 : 1);
    }
    if (replace) history.replaceState(next, '', hash);
    else history.pushState(next, '', hash);
    navigationSequence++;
  }
  async function restore(saved = {}, startup = false) {
    const seq = ++navigationSequence, startingHash=location.hash;
    const current=()=>seq===navigationSequence && location.hash===startingHash;
    const explicit = readHash();
    const route = explicit || {view: Object.hasOwn(VIEWS, saved.view) ? saved.view : 'mistakes',
      conversation_id: saved.view === 'library' ? saved.conversation_id : null};
    const snapshot = history.state || {};
    await setFilters(snapshot.library || saved);
    if (!current()) return;
    if (state.view === 'library' || route.view === 'library') clearDetail();
    await switchView(route.view, {record:false, viewContext:snapshot.viewContext});
    if (!current()) return;
    if (route.view === 'library' && route.conversation_id) {
      await openConversation(route.conversation_id, route.message_id, {record:false,path:route.path_message_id});
    }
    if (!current()) return;
    if (snapshot.viewContext && !['stats','prep'].includes(route.view)) await controls(route.view)?.restoreViewState?.(snapshot.viewContext, route.view);
    if (!current()) return;
    if (Number.isFinite(snapshot.scrollY)) window.scrollTo(0,snapshot.scrollY);
    document.dispatchEvent(new CustomEvent('studyvault:route-restored',{detail:{view:route.view}}));
    if (current() && (startup || !explicit)) {
      history.replaceState({...snapshot,library:filters()}, '', hashFor(route.view,route.conversation_id,route.message_id,route.path_message_id));
    }
    if(seq===navigationSequence) restoredHash=location.hash;
  }
  async function finishStartup(saved) {
    while(pendingStartupNavigation || restoredHash!==location.hash) {
      pendingStartupNavigation=false;
      await restore(saved,true);
    }
  }
  window.addEventListener('hashchange', () => {
    if(window.studyReady) restore().catch(showError);
    else { pendingStartupNavigation=true; ++navigationSequence; }
  });
  window.studyNavigation = {visit, filters, setFilters, rememberFilters, restore, finishStartup,
    messageURL(cid, mid, path) { const url = new URL(location.href); url.hash = hashFor('library', cid, mid, path); return url.href; }};
})();
