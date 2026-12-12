
// getAPIHeaders() lives in includes/auth.js, loaded ahead of this file.

const quillEditor = document.getElementById('quill-editor');
const quillView = document.getElementById('view');
const quillViewHTML = document.getElementById('htmlView');

// The seed-data resync buttons (and reset_data(), which called
// GET /api/load-buttons/{button}) were removed with that route in the v2
// refactor's step 1: every call site had long been commented out, and the route
// replaced a user's LLMs and channels from a GET. 04a retires it for
// POST /api/v2/defaults:restore, which only adds missing rows.

quillEditor.addEventListener('editorInit', event => {
  /*quillEditor.content = JSON.stringify({ ops: [{ insert: '' }] });
  quillView.content = JSON.stringify({ ops: [{ insert: '' }] });*/
  // Do NOT blank .content here. editorInit fires at the end of the component's
  // componentDidLoad (deferred another macrotask by a setTimeout), and that can't
  // run until Quill has downloaded from its CDN - while refreshScreenContent()
  // runs off a chain of fast same-origin API calls. When the API chain wins the
  // race, clearing here wiped the history that had just been loaded into both
  // panes. Both elements already declare content="" in index.html, so there is
  // nothing to clear.
  //
  // Instead, cover the opposite ordering: if the editor finished initialising
  // after the dropdown cascade already settled, re-apply the stored content.
  // refreshScreenContent() is self-guarding (it no-ops unless project, item and
  // channel are all selected), so this is safe whichever side wins.
  refreshScreenContent();
});

/*
quillEditor.addEventListener('editorChange', event => {
  console.log('editorChange', event.detail);
});

quillEditor.addEventListener('editorSelectionChange', event => {
  console.log('editorSelectionChange', event.detail);
});

quillEditor.addEventListener('editorFocus', event => {
  console.log('editorFocus', event.detail);
});

quillEditor.addEventListener('editorBlur', event => {
  console.log('editorBlur', event.detail);
});*/