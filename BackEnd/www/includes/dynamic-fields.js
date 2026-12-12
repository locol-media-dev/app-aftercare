
// getAPIHeaders() lives in includes/auth.js, loaded ahead of this file.

const submitPromptButton = document.getElementById('submit_prompt');
submitPromptButton.onclick = () => {
  pushPromt2Backend();
};

const saveContentButton = document.getElementById('save_content');
saveContentButton.onclick = () => {
  saveContent2Backend();
};

let content_save = []

function updateContentSave(id, value) {
  var existingField = content_save.find(function (item) {
    return item.id == id;
  });

  if (existingField) {
    // Update the existing field's value
    existingField.value = value;
  } else {
    // Add new field to the array
    content_save.push({ id: id, value: value });
  }
}

function createContentFields(fieldNames, old_fields) {
  // Assuming you have a container element in your HTML with the ID 'content_fields'
  const content_fields = document.getElementById('content_fields');


  // save current field values
  // content_save = (typeof content_save != 'undefined' && content_save instanceof Array) ? content_save : []
  old_fields.forEach(function (id) {
    var field = document.getElementById("field_" + id);
    if (field) {
      updateContentSave(id, field.value)
    }
  });
  content_fields.textContent = '';
  fieldNames.forEach(function (fieldName) {

    if (fieldName != "Content") {
      const content_container = document.createElement('div');
      const label = document.createElement('label');
      label.textContent = fieldName + ': ';
      const input = document.createElement('textarea');
      input.id = "field_" + fieldName;
      content_container.appendChild(label);
      content_container.appendChild(input);
      content_fields.appendChild(content_container);
      document.getElementById("field_" + fieldName).value = content_save.find(item => item.id == fieldName) ? content_save.find(item => item.id == fieldName).value : null;
      content_fields.appendChild(document.createElement('br'));
    }
  });
}

function extractBracedStrings(str) {
  const results = [];
  let braceCount = 0;
  let startIndex = -1;

  for (let i = 0; i < str.length; i++) {
    if (str[i] === '{') {
      if (braceCount === 0) {
        startIndex = i + 1;
      }
      braceCount++;
    } else if (str[i] === '}') {
      braceCount--;
      if (braceCount === 0 && startIndex !== -1) {
        const found_field = str.substring(startIndex, i);
        if (!results.includes(found_field)) {
          results.push(found_field);
        }
        startIndex = -1;
      }
    }
  }

  return results;
}

function substitutePlaceholder(template, name, value) {
  // split/join, not String.replace: replace() with a string pattern substitutes
  // only the FIRST match - a template using {Topic} twice would send one literal
  // {Topic} to the model - and treats $&, $`, $' and $$ in the *value* as
  // replacement patterns, so a field value or draft containing them would be
  // corrupted on its way out.
  return template.split("{" + name + "}").join(value);
}

function assemblePrompt(templateText, liveContentHtml) {
  // Shared by both write paths. They diverged once already (finding 2) because
  // this loop was copy-pasted into each of them.
  //
  // Assigns the cross-file current_fields global on the way through:
  // prompt-window.js reads it back as old_fields when the user switches template,
  // to carry field values across.
  current_fields = extractBracedStrings(templateText);
  let prompt = templateText;

  current_fields.forEach(function (id) {
    const field = document.getElementById("field_" + id);
    if (field) {
      prompt = substitutePlaceholder(prompt, id, field.value);
      updateContentSave(id, field.value);
    } else if (id == "Content") {
      // {Content} has no textarea - it is filled from the editor body itself.
      prompt = substitutePlaceholder(prompt, id, liveContentHtml);
    }
  });

  return prompt;
}

// ---- D3 drafting (step 3): draft versions over /api/v2 ------------------------------
// The editor no longer sends prompt context to be stored with each draft (content,
// fields, template text, panel sizes). It says which version its text started from
// (base_version_id), and the server refuses a save or re-prompt from an outdated one
// with 409. Field values, panel sizes, the chosen template and LLM are layout, kept in
// this browser's localStorage per idea.

let currentVersionId = null;   // the version on screen: the base of the next save or re-prompt

function draftsBase() {
  return `/api/v2/projects/${encodeURIComponent(projectDropdown.selectedEntry)}` +
         `/ideas/${encodeURIComponent(itemDropdown.selectedEntry)}`;
}

function editorStateKey() {
  return `aftercare.editor.${projectDropdown.selectedEntry}.${itemDropdown.selectedEntry}`;
}

function saveEditorState() {
  try {
    localStorage.setItem(editorStateKey(), JSON.stringify({
      fields: content_save,
      panels: getPanelFractions(),
      prompt_id: prompt_template ? prompt_template.id : null,
      llm: llmDropdown ? llmDropdown.selectedEntry : null
    }));
  } catch (e) {
    console.warn(`Could not keep the editor layout: ${e.message}`);
  }
}

function loadEditorState() {
  try {
    return JSON.parse(localStorage.getItem(editorStateKey()) || 'null');
  } catch (e) {
    return null;
  }
}

function draftFailed(res, body, what) {
  // 409: another tab or the user's assistant saved a newer version since this one opened.
  if (res.status === 409) {
    if (confirm('This draft changed since you opened it (a newer version was saved ' +
                'elsewhere). Load the newest version now? Text you have not saved will be ' +
                'replaced, so copy anything you want to keep first.')) {
      refreshScreenContent();
    }
    return;
  }
  const message = (body && body.detail && body.detail.message) ||
                  (body && typeof body.detail === 'string' && body.detail) ||
                  `HTTP ${res.status}`;
  alert(`Could not ${what}: ${message}`);
}

function pushPromt2Backend() {
  // fill out the prompt template and send it as the instruction
  if (!projectDropdown.selectedEntry || !itemDropdown.selectedEntry) {
    alert('Choose a project and an idea first.');
    return;
  }
  const promptEditor = document.getElementById('prompt-editor');
  const liveContentHtml = getLiveQuillHtml('quill-editor');
  const prompt = assemblePrompt(promptEditor.innerText, liveContentHtml);
  let currentPanels = getPanelFractions();

  fetch(`${draftsBase()}/drafts:revise`, {
    method: 'POST',
    headers: getAPIHeaders(),
    body: JSON.stringify({
      "instruction": prompt,
      "base_version_id": currentVersionId,
      "template_id": prompt_template ? prompt_template.id : null,
      "llm_id": llmDropdown.selectedEntry || null
    })
  }).then(async res => {
    const body = await res.json().catch(() => null);
    if (!res.ok) {
      draftFailed(res, body, 're-prompt this draft');
      return;
    }
    currentVersionId = body.id;
    quillEditor.content = JSON.stringify(body.delta);
    appendHistoryDisplay(body.created_at, quillEditor.content);
    setPanelFractions(currentPanels);
    saveEditorState();
  });
}

function getLiveQuillInstance(customElementId) {
  // The .content Stencil prop is only ever set programmatically (e.g. after an
  // LLM response or history reload) and never reflects live typing, since
  // nothing writes editor state back into it on text-change. Everything that
  // needs what the user can actually see has to go to the Quill instance.
  const wrapper = document.getElementById(customElementId);
  const editorNode = wrapper && wrapper.querySelector('[quill-editor]');
  return (editorNode && Quill.find(editorNode)) || null;
}

function getLiveQuillContent(customElementId) {
  const quill = getLiveQuillInstance(customElementId);
  if (!quill) {
    const wrapper = document.getElementById(customElementId);
    return wrapper ? wrapper.content : ""; // fallback to the (possibly stale) prop
  }
  // getContents() returns a Delta instance; JSON.stringify(delta) serializes
  // to {"ops": [...]} (its own properties), not the bare [...] array that
  // html_to_delta()/appendHistoryDisplay()/the rest of this codebase expect.
  return JSON.stringify(quill.getContents().ops);
}

function getLiveQuillHtml(customElementId) {
  // For {Content}: the model is told to emit p/b/i/ul/h1/h2 and its reply comes
  // back through html_to_delta(), so feeding the draft in as HTML is what lets
  // bold/lists/headings survive an iterative "rewrite this shorter" round trip.
  const quill = getLiveQuillInstance(customElementId);
  if (!quill) {
    console.warn(`No Quill instance for #${customElementId}; sending empty {Content}`);
    return "";
  }
  // Defensive: getSemanticHTML() emitted &nbsp; for ordinary spaces in the
  // 2.0.0-rc.0 build this page used to load from a CDN, which left the model
  // reading entities instead of prose. The vendored 2.0.2 no longer does it, so
  // this is a no-op there - kept so a version change can't quietly reintroduce it.
  return quill.getSemanticHTML().replace(/&nbsp;/g, ' ');
}

function saveContent2Backend() {
  // Save what's on screen as the idea's newest version, without an AI call
  if (!projectDropdown.selectedEntry || !itemDropdown.selectedEntry) {
    alert('Choose a project and an idea first.');
    return;
  }
  const liveContent = getLiveQuillContent('quill-editor');
  const liveContentHtml = getLiveQuillHtml('quill-editor');
  let currentPanels = getPanelFractions();
  let delta = null;
  try { delta = JSON.parse(liveContent); } catch (e) { delta = null; }

  fetch(`${draftsBase()}/drafts`, {
    method: 'POST',
    headers: getAPIHeaders(),
    body: JSON.stringify({
      "html": liveContentHtml,
      "delta": Array.isArray(delta) ? delta : null,
      "base_version_id": currentVersionId
    })
  }).then(async res => {
    const body = await res.json().catch(() => null);
    if (!res.ok) {
      draftFailed(res, body, 'save this draft');
      return;
    }
    currentVersionId = body.id;
    appendHistoryDisplay(body.created_at, liveContent);
    setPanelFractions(currentPanels);
    saveEditorState();
  });
}

function refreshScreenContent() {
  if (
    projectDropdown && projectDropdown.selectedEntry != null &&
    itemDropdown && itemDropdown.selectedEntry != null
  ) {
    fetch(`${draftsBase()}/drafts?limit=50`, {
      method: 'GET',
      headers: getAPIHeaders()
    }).then(res => {
      if (!res.ok) {
        // Without this the error body would fall through to the success path below.
        throw new Error(`draft history failed: HTTP ${res.status} ${res.statusText}`);
      }
      return res.json();
    })
      .then(page => {
        const versions = page && Array.isArray(page.items) ? page.items : null;
        if (!versions) {
          // Log the shape, not the payload - a draft carries the user's content.
          console.error('draft history returned an unexpected payload; not restoring.');
          return;
        }
        if (versions.length === 0) {
          currentVersionId = null;
          console.log('This idea has no draft yet; nothing to restore.');
          return;
        }

        // Newest first: the first one is the current draft (one definition, L-06).
        currentVersionId = versions[0].id;
        quillEditor.content = JSON.stringify(versions[0].delta);
        quillView.content = '';
        for (let i = versions.length - 1; i >= 0; i--) {
          appendHistoryDisplay(versions[i].created_at, JSON.stringify(versions[i].delta));
        }

        // Layout and field values from this browser, best effort, each step isolated.
        const state = loadEditorState() || {};
        content_save = Array.isArray(state.fields) ? state.fields : [];
        const promptId = state.prompt_id || versions[0].template_id;
        try {
          let promptSelected = findPromptById(promptId);
          if (promptSelected) {
            selectPromptEntry(promptSelected);
          } else if (promptId) {
            setTimeout(() => {
              try {
                const later = findPromptById(promptId);
                if (later) selectPromptEntry(later);
              } catch (e) {
                console.warn(`Error restoring prompt template: ${e.message}`);
              }
            }, "1000");
          }
        } catch (e) {
          console.warn(`Error restoring prompt template: ${e.message}`);
        }
        try {
          if (state.panels) {
            setPanelFractions(state.panels);
          }
        } catch (e) {
          console.warn(`Error restoring panel sizes: ${e.message}`);
        }
        try {
          const llm = state.llm || versions[0].llm_id;
          if (llm) llmDropdown.updateSelectedLLM(llm);
        } catch (e) {
          console.warn(`Error restoring LLM selection: ${e.message}`);
        }
      })
      .catch(err => {
        console.error(`Error restoring screen content: ${err.message}`);
      });
  }
}

function appendHistoryDisplay(timestamp, content) {
  if (content != "") {
    let tail = (quillView.content == "") ? "]" : ("," + quillView.content.slice(1,-1) + "]")
    let history = `[{"insert": "\\n\\n------------------- ${timestamp} -------------------\\n\\n"},` + content.slice(1,-1) + tail
      quillView.content = history
  }

}


/*
const toggleBtn = document.getElementById("toggleBtn");
let ragOnOff = false;

toggleBtn.addEventListener("click", () => {
    ragOnOff = !ragOnOff;
    toggleBtn.classList.toggle("animate-button", ragOnOff);
    toggleBtn.textContent = ragOnOff ? "RAG on" : "RAG off";
});
*/
