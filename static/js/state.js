// Shared app state: /api/me plus cached course list.
import {get} from './api.js';

export const state = {me: null, courses: null, listeners: new Set()};

export async function loadMe() {
  state.me = await get('/api/me');
  for (const fn of state.listeners) fn(state.me);
  return state.me;
}
export const refreshMe = () => loadMe().catch(() => null);
export const onMe = fn => state.listeners.add(fn);

export async function courses(force = false) {
  if (!state.courses || force) state.courses = await get('/api/courses');
  return state.courses;
}
export const invalidateCourses = () => { state.courses = null; };

export function pointsOf(list, courseId) {
  if (courseId) return list.find(c => String(c.course_id) === String(courseId))?.points || [];
  return list.flatMap(c => c.points.map(p => ({...p, course_name: c.course_name, course_id: c.course_id})));
}
