
//new Dropdown('locol-item', [{ id: 'yyy1', item: 'Alpha' }, { id: 'yyy2', item: 'Beta' }, { id: 'yyy3',  item: 'Gamma' }]);

let projectDropdown
let itemDropdown
let channelDropdown
let llmDropdown
// The LLM the user chose for generation (CORE-23); the editor falls back to it
// whenever an item has no single LLM of its own.
let pipelineLLMId = null
let promptArray

// getAPIHeaders() lives in includes/auth.js, loaded ahead of this file. So does
// the session token capture that used to happen here - by the time this runs the
// token is already in the cookie and stripped back out of the URL.

// Function to get the deep-link target from the URL
function getUrlParameters() {
    const urlParams = new URLSearchParams(window.location.search);

    return {
        project_id: urlParams.get('project_id'),
        item_id: urlParams.get('item_id')
    };
}

// Function to auto-select project and item from URL parameters
function autoSelectFromUrlParams(projectData, urlParams) {
    if (urlParams.project_id) {
        // Find project by ID
        const projectToSelect = projectData.find(project => project.id === urlParams.project_id);
        if (projectToSelect) {
            console.log(`Auto-selecting project: ${projectToSelect.name} (${projectToSelect.id})`);
            projectDropdown.selectSpecificEntry(projectToSelect);
            
            // If item_id is also provided, wait for items to load and then select
            if (urlParams.item_id) {
                // Set a flag to auto-select item after items are loaded
                window.autoSelectItemId = urlParams.item_id;
            }
        } else {
            console.warn(`Project with id ${urlParams.project_id} not found`);
        }
    }
}

// Process URL parameters on page load (including JWT)
const urlParams = getUrlParameters();

// The project and idea lists are read-only here (v2 refactor step 4): projects are
// created, renamed and deleted on the Campaign Projects page, and an idea is a post
// idea of its project - the editor never rewrites either list. It used to send its
// whole list back to /api/persist-projects/, so a stale copy deleted projects.
fetch('/api/v2/projects', {
    method: 'GET',
    headers: getAPIHeaders()
    }).then(res => res.json())
    .then(body => {
        const res = (body.items || []).map(p => ({ id: p.id, name: p.name }));
        projectDropdown = new Dropdown('locol-project', doNothing, refreshItemDropdown, res, readOnly=true);
        itemDropdown = new Dropdown('locol-item', doNothing, checkItemLLMChannelCombos, [], readOnly=true);
        
        // Auto-select project and item from URL parameters
        if (urlParams.project_id || urlParams.item_id) {
            autoSelectFromUrlParams(res, urlParams);
        }
    }
    );

fetch('/api/v2/channels', {
  method: 'GET',
  headers: getAPIHeaders()
  }).then(res => res.json())
  .then(body => {
      const res = (body.items || []).map(c => ({ id: c.id, name: c.name }));
      channelDropdown = new Dropdown('locol-channel',doNothing, refreshPromptList, res,readOnly=true);
  }
  );

// The user's LLMs plus the provider-plugin LLMs they can use now (CORE-53).
fetch('/api/v2/llms?include_providers=true', {
  method: 'GET',
  headers: getAPIHeaders()
  }).then(res => res.json())
  .then(body => {
      const res = (body.items || []).map(l => ({ id: l.id, name: l.name, model: l.model }));
      llmDropdown = new Dropdown('locol-llm',doNothing, doNothing, res, readOnly=true);
      // Start on the LLM the user chose for generation in Config Manager (CORE-23).
      // An item's own history still wins: setLLMAndChannelSelections() overrides this.
      return fetch('/api/v2/llm-selection', { method: 'GET', headers: getAPIHeaders() })
        .then(r => r.ok ? r.json() : null)
        .then(selection => {
          if (selection && selection.llm_id) {
            pipelineLLMId = selection.llm_id;
            if (!llmDropdown.selectedEntry) {
              llmDropdown.updateSelectedLLM(pipelineLLMId);
            }
          }
        })
        .catch(error => console.warn(`Could not read the LLM in use: ${error.message}`));
  }
  );

  // Choosing an LLM used to call /api/open-llm/{id}, which built an agent and said
  // nothing the editor used. It is gone (v2); POST /api/v2/llms/{id}:test checks one.

function doNothing() {
  return 
} 

  function refreshItemDropdown(selected) {
    // Clear item, channel, and LLM selections when a new project is selected
    // Use setTimeout to ensure dropdowns are initialized
    setTimeout(() => {
      clearItemChannelLLMSelections();
    }, 100);
    
    fetch(`/api/v2/projects/${encodeURIComponent(selected)}/ideas`, {
      method: 'GET',
      headers: getAPIHeaders()
      }).then(res => res.json())
      .then(body => {
          // The project's post ideas, in order: the same list Campaign Projects shows (L-01).
          const res = (body.items || []).map(i => ({ id: i.id, name: i.title, parent: selected }));
          // First refresh the dropdown with the new items
          itemDropdown.refreshDropdown(selected,res);
          
          // Auto-select item if autoSelectItemId is set
          if (window.autoSelectItemId) {
              const itemToSelect = res.find(item => item.id === window.autoSelectItemId);
              if (itemToSelect) {
                  console.log(`Auto-selecting item: ${itemToSelect.name} (${itemToSelect.id})`);
                  // Use longer timeout to ensure dropdown is fully refreshed and DOM updated
                  setTimeout(() => {
                      // Double-check that the item exists in the dropdown's entries
                      const dropdownItem = itemDropdown.entries.find(item => item.id === window.autoSelectItemId);
                      if (dropdownItem) {
                          itemDropdown.selectSpecificEntry(dropdownItem);
                          console.log(`Successfully auto-selected item: ${dropdownItem.name}`);
                      } else {
                          console.warn(`Item ${window.autoSelectItemId} not found in dropdown entries after refresh`);
                      }
                      // Clear the flag after use
                      window.autoSelectItemId = null;
                  }, 300);
              } else {
                  console.warn(`Item with id ${window.autoSelectItemId} not found in API response`);
                  window.autoSelectItemId = null;
              }
          }
      }
      );
  }

  function refreshPromptList(selected) {
    // GET /api/v2/channels/{channel}/templates: a JSON array of {id, name, template,
    // tags} (step 6). It used to be a JSON string with each template's tags a string again.
    fetch(`/api/v2/channels/${encodeURIComponent(selected)}/templates`, {
      method: 'GET',
      headers: getAPIHeaders()
      }).then(res => res.ok ? res.json() : [])
      .then(res => {
        promptArray = Array.isArray(res) ? res : [];
          // refresh prompt list
          refreshFilteredPromptList(promptArray)
          const tag_array = [...new Set(promptArray.flatMap(obj => obj.tags || []))]
            locolPromptFilterGenerateDropdowns(tag_array);
      }
      );
  }
  function refreshFilteredPromptList(currentArray) {
          // refresh prompt list
          const promptContainer = document.getElementById('entryContainer');
          promptContainer.innerHTML = '';
          currentArray.forEach((entry) => {
            const entryContainer = document.getElementById('entryContainer');
            const entryDiv = document.createElement('div');
            entryDiv.textContent = entry.name;
            entryDiv.classList.add('entry');
            entryDiv.id = entry.id;
            entryDiv.template = entry.template;     
            // Add click event listener to each entry
            entryDiv.addEventListener('click', () => selectPromptEntry(entryDiv));      
            entryContainer.appendChild(entryDiv);
          })
        }

function checkItemLLMChannelCombos(itemId) {
  // When an idea is chosen, select the channel and LLM of its current draft (its newest
  // version, GET .../draft). An idea with no draft clears them.
  if (!itemId || !projectDropdown || !projectDropdown.selectedEntry) {
    clearLLMAndChannelSelections();
    return;
  }

  fetch(`/api/v2/projects/${encodeURIComponent(projectDropdown.selectedEntry)}` +
        `/ideas/${encodeURIComponent(itemId)}/draft`, {
    method: 'GET',
    headers: getAPIHeaders()
  })
  .then(response => {
    if (response.status === 404) {
      return null;   // no draft yet (or the idea is gone)
    }
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  })
  .then(version => {
    if (version) {
      setLLMAndChannelSelections(version.llm_id, version.channel_id);
    } else {
      clearLLMAndChannelSelections();
    }
  })
  .catch(error => {
    console.error(`Error reading the current draft: ${error.message}`);
    clearLLMAndChannelSelections();
  });
}

function setLLMAndChannelSelections(llmId, channelId) {
  // Set LLM dropdown selection
  if (llmDropdown && llmId) {
    llmDropdown.updateSelectedLLM(llmId);
  }
  
  // Set Channel dropdown selection  
  if (channelDropdown && channelId) {
    const channelEntry = channelDropdown.entries.find(entry => entry.id === channelId);
    if (channelEntry) {
      channelDropdown.updateSelectedEntry(channelEntry, channelId);
    }
  }
  
  console.log(`Set LLM to: ${llmId}, Channel to: ${channelId}`);
}

function clearLLMAndChannelSelections() {
  // Clear LLM dropdown selection, back to the LLM in use for generation if known
  if (llmDropdown && llmDropdown.singleEntryDiv && llmDropdown.scrollableContainer) {
    llmDropdown.selectedEntry = null;
    llmDropdown.singleEntryDiv.textContent = 'None';
    // Remove selected class from all entries
    try {
      Array.from(llmDropdown.scrollableContainer.querySelectorAll('.aftercare-entry')).forEach(entry => {
        entry.classList.remove('selected');
      });
    } catch (e) {
      console.log('LLM dropdown not fully initialized yet');
    }
    if (pipelineLLMId) {
      llmDropdown.updateSelectedLLM(pipelineLLMId);
    }
  }
  
  // Clear Channel dropdown selection
  if (channelDropdown && channelDropdown.singleEntryDiv && channelDropdown.scrollableContainer) {
    channelDropdown.selectedEntry = null;
    channelDropdown.singleEntryDiv.textContent = 'None';
    // Remove selected class from all entries
    try {
      Array.from(channelDropdown.scrollableContainer.querySelectorAll('.aftercare-entry')).forEach(entry => {
        entry.classList.remove('selected');
      });
    } catch (e) {
      console.log('Channel dropdown not fully initialized yet');
    }
  }
  
  console.log('Cleared LLM and Channel selections');
}

function clearItemChannelLLMSelections() {
  // Clear Item dropdown selection
  if (itemDropdown && itemDropdown.singleEntryDiv && itemDropdown.scrollableContainer) {
    itemDropdown.selectedEntry = null;
    itemDropdown.singleEntryDiv.textContent = 'None';
    // Remove selected class from all entries
    try {
      Array.from(itemDropdown.scrollableContainer.querySelectorAll('.aftercare-entry')).forEach(entry => {
        entry.classList.remove('selected');
      });
    } catch (e) {
      console.log('Item dropdown not fully initialized yet');
    }
  }
  
  // Clear LLM and Channel selections (reuse existing function)
  clearLLMAndChannelSelections();
  
  console.log('Cleared Item, LLM and Channel selections');
}
