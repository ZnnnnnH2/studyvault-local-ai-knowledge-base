// Editable property values shared by card and conversation pages.
import {h, tag, colorFor, nameTag, empty, selectMenu, toastError, toast, OUTCOME, STATUS, outcomeTag, statusTag} from './ui.js';
import {post} from './api.js';
import {courses, invalidateCourses, pointsOf} from './state.js';

// obj has course_id/course_name/point_id/point_name; save(patch) returns updated obj.
export function courseValue(obj) { return obj.course_name ? nameTag(obj.course_name) : empty(); }
export function pointValue(obj) { return obj.point_name ? nameTag(obj.point_name) : empty(); }

export async function pickCourse(anchor, obj, save) {
  let list;
  try { list = await courses(); } catch (e) { toastError(e); return; }
  selectMenu(anchor, {
    options: list.map(c => ({value: c.course_id, label: c.course_name})),
    value: obj.course_id,
    onPick: id => save({course_id: id, point_id: null}),
    onCreate: async name => {
      try {
        const c = await post('/api/courses', {name});
        invalidateCourses();
        await save({course_id: c.course_id, point_id: null});
      } catch (e) { toastError(e); }
    },
    onClear: () => save({course_id: null, point_id: null}),
  });
}

export async function pickPoint(anchor, obj, save) {
  if (!obj.course_id) { toast('先选课程'); return; }
  let list;
  try { list = await courses(); } catch (e) { toastError(e); return; }
  selectMenu(anchor, {
    options: pointsOf(list, obj.course_id).map(p => ({value: p.point_id, label: p.point_name})),
    value: obj.point_id,
    onPick: id => save({point_id: id}),
    onCreate: async name => {
      try {
        const p = await post(`/api/courses/${obj.course_id}/points`, {name});
        invalidateCourses();
        await save({point_id: p.point_id});
      } catch (e) { toastError(e); }
    },
    onClear: () => save({point_id: null}),
  });
}

export function pickOutcome(anchor, value, save) {
  selectMenu(anchor, {
    options: Object.entries(OUTCOME).map(([k, [label, color]]) => ({value: k, label, tag: tag(label, color)})),
    value, onPick: v => save({outcome: v}),
  });
}

export function pickStatus(anchor, value, save) {
  selectMenu(anchor, {
    options: Object.entries(STATUS).map(([k, [label, color]]) => ({value: k, label, tag: tag(label, color)})),
    value, onPick: v => save({status: v}),
  });
}

export {outcomeTag, statusTag, colorFor};
