/* Small inline glyphs on a 24-unit grid. Text and network data never enter SVG. */
const strokes = {
 grid: 'M4 3h5a1 1 0 011 1v5a1 1 0 01-1 1H4a1 1 0 01-1-1V4a1 1 0 011-1Zm11 0h5a1 1 0 011 1v5a1 1 0 01-1 1h-5a1 1 0 01-1-1V4a1 1 0 011-1ZM4 14h5a1 1 0 011 1v5a1 1 0 01-1 1H4a1 1 0 01-1-1v-5a1 1 0 011-1Zm11 0h5a1 1 0 011 1v5a1 1 0 01-1 1h-5a1 1 0 01-1-1v-5a1 1 0 011-1Z',
 chat: 'M6 4h12a3 3 0 013 3v9a3 3 0 01-3 3H9l-6 3V7a3 3 0 013-3ZM8 10h8m-8 4h5',
 route: 'M5 9a3 3 0 100-6 3 3 0 000 6Zm14 12a3 3 0 100-6 3 3 0 000 6ZM8 6h9a3 3 0 010 6H7a3 3 0 100 6h9',
 box: 'm12 2 9 5v10l-9 5-9-5V7l9-5ZM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5',
 pulse: 'M2 12h5l3-9 4 18 3-9h5',
 tune: 'M3 7h4m5 0h9M3 17h9m5 0h4M7 7a2.5 2.5 0 105 0 2.5 2.5 0 10-5 0Zm5 10a2.5 2.5 0 105 0 2.5 2.5 0 10-5 0Z',
 search: 'M18 10.5a7.5 7.5 0 11-15 0 7.5 7.5 0 0115 0ZM16 16l5 5',
 refresh: 'M20 9a8 8 0 00-14-3l-2 3m0-5v5h5m-5 6a8 8 0 0014 3l2-3m0 5v-5h-5',
 terminal: 'M4 4h16a2 2 0 012 2v12a2 2 0 01-2 2H4a2 2 0 01-2-2V6a2 2 0 012-2Zm3 5 3 3-3 3m6 0h4',
 folder: 'M2 6a2 2 0 012-2h5l2 3h9a2 2 0 012 2v9a2 2 0 01-2 2H4a2 2 0 01-2-2Z',
 swap: 'm8 8 4-4 4 4m-8 8 4 4 4-4', help:'M21 12a9 9 0 11-18 0 9 9 0 0118 0Zm-12-3a3 3 0 116 0c0 2-3 2-3 5m0 3h.1',
 copy: 'M10 8h9a2 2 0 012 2v9a2 2 0 01-2 2h-9a2 2 0 01-2-2v-9a2 2 0 012-2ZM4 16a2 2 0 01-1-2V5a2 2 0 012-2h9a2 2 0 012 2',
 star: 'M11 3c0 6-3 9-9 9 6 0 9 3 9 9 0-6 3-9 9-9-6 0-9-3-9-9Zm8-1v5m-2.5-2.5h5',
 arrow: 'M4 12h16m-6-6 6 6-6 6', chevron:'m9 6 6 6-6 6', up:'M12 20V4m-7 7 7-7 7 7', plus:'M12 5v14M5 12h14',
 branches: 'M3 6h4c6 0 4 12 10 12h4m-4-4 4 4-4 4M3 18h4c6 0 4-12 10-12h4m-4-4 4 4-4 4',
 monitor: 'M4 4h16a2 2 0 012 2v10a2 2 0 01-2 2H4a2 2 0 01-2-2V6a2 2 0 012-2Zm8 14v3m-4 0h8M7 9l2 2-2 2m5 0h4',
 wallet: 'M19 8V5a1 1 0 00-1-1H6a3 3 0 000 6h15v10H6a3 3 0 01-3-3V7m18 6h-5a2 2 0 000 4h5',
 shield: 'M12 2 4 5v6c0 5 3 8 8 11 5-3 8-6 8-11V5l-8-3ZM8 12l3 3 5-6',
 time: 'M21 12a9 9 0 11-18 0 9 9 0 0118 0Zm-9-5v5l3 2',
 check: 'm4 12 5 5L20 6', send:'m4 4 17 8-17 8 3-8-3-8Zm3 8h14',
 stop:'M5 5h14v14H5Z', clear:'M3 6h18m-15 0 1 15h10l1-15M9 6V3h6v3m-5 4v7m4-7v7',
 file:'M5 3h9l5 5v13H5V3Zm9 0v6h5M9 13h6m-6 4h4',
 eye:'M2 12Q12-3 22 12 12 27 2 12ZM15 12a3 3 0 11-6 0 3 3 0 016 0Z',
 code:'m8 7-5 5 5 5m8-10 5 5-5 5M14 4l-4 16',
 expand:'M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5',
 bolt:'m13 2-9 12h7l-1 8 10-13h-8l1-7Z'
};
function icon(name) {
 return '<svg aria-hidden="true" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="'+strokes[name]+'"/></svg>';
}
document.querySelectorAll('[data-icon]').forEach(node => node.outerHTML = icon(node.dataset.icon));
