(function () {
  "use strict";

  function resetSubmittingForms() {
    document.querySelectorAll("form[data-submitting='true']").forEach(function (form) {
      delete form.dataset.submitting;
      form.removeAttribute("aria-busy");
      const submit = form.querySelector('button[type="submit"], input[type="submit"]');
      if (submit) {
        submit.disabled = false;
        if (submit.tagName === "BUTTON" && submit.dataset.originalText) {
          submit.textContent = submit.dataset.originalText;
        }
      }
    });
  }

  // Restore interactive state when navigating via browser Back/Forward cache.
  window.addEventListener("pageshow", resetSubmittingForms);

  // Dismissible flash alerts.
  document.querySelectorAll("[data-dismiss-flash]").forEach(function (button) {
    button.addEventListener("click", function () {
      const alertEl = button.closest(".flash");
      if (alertEl) alertEl.remove();
    });
  });

  // Confirm irreversible actions before duplicate-submit protection locks the form.
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (!window.confirm(form.dataset.confirm || "Continue with this action?")) {
        event.preventDefault();
      }
    });
  });

  // Replace CSP-blocked javascript: navigation with a same-origin event handler.
  document.querySelectorAll("[data-back]").forEach(function (link) {
    link.addEventListener("click", function (event) {
      event.preventDefault();
      if (window.history.length > 1) window.history.back();
      else window.location.assign("/");
    });
  });

  // Duplicate-submit protection that never locks out file-download forms permanently.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      // An earlier confirmation handler may have cancelled the submission.
      if (event.defaultPrevented) {
        return;
      }
      if (form.dataset.noLock === "true") {
        return;
      }
      if (form.dataset.submitting === "true") {
        event.preventDefault();
        return;
      }
      form.dataset.submitting = "true";
      form.setAttribute("aria-busy", "true");
      const submit = form.querySelector('button[type="submit"], input[type="submit"]');
      if (submit) {
        submit.disabled = true;
        if (submit.tagName === "BUTTON") {
          submit.dataset.originalText = submit.textContent;
          submit.textContent = "Submitting…";
        }
      }
      // Safety reset for attachment downloads that keep the user on the same page.
      if (form.dataset.downloadForm === "true") {
        window.setTimeout(resetSubmittingForms, 4000);
      }
    });
  });

  // Accessible drag-and-drop + client-side extension/size validation (mirrors server limits).
  function validateFileSelection(input, file, errorBox) {
    if (errorBox) errorBox.textContent = "";
    if (!file) return true;
    const allowedAttr = input.getAttribute("accept") || ".csv,.tsv,.xlsx,.json,.jsonl,.ndjson,.parquet";
    const allowed = allowedAttr.split(",").map(function (s) { return s.trim().toLowerCase(); });
    const dotIdx = file.name.lastIndexOf(".");
    const ext = dotIdx >= 0 ? file.name.slice(dotIdx).toLowerCase() : "";
    if (!allowed.includes(ext)) {
      if (errorBox) errorBox.textContent = "Unsupported file type. Choose one of the supported tabular formats listed above.";
      return false;
    }
    const maxMb = Number(input.dataset.maxMb || "20");
    if (file.size > maxMb * 1024 * 1024) {
      if (errorBox) errorBox.textContent = "File exceeds the " + maxMb + " MB upload limit.";
      return false;
    }
    return true;
  }

  document.querySelectorAll("input[type=file]").forEach(function (input) {
    const form = input.closest("form");
    const dropzone = form ? form.querySelector(".dropzone") : null;
    const label = form ? form.querySelector("[data-file-name]") : null;
    const errorBox = form ? form.querySelector("[data-file-error]") : null;

    function updateName() {
      const file = input.files && input.files.length ? input.files[0] : null;
      if (!validateFileSelection(input, file, errorBox)) {
        input.value = "";
        if (label) label.textContent = "No file selected";
        return;
      }
      if (label) {
        label.textContent = file
          ? file.name + " (" + (file.size / (1024 * 1024)).toFixed(2) + " MB)"
          : "No file selected";
      }
    }

    input.addEventListener("change", updateName);

    if (dropzone) {
      ["dragenter", "dragover"].forEach(function (evtName) {
        dropzone.addEventListener(evtName, function (event) {
          event.preventDefault();
          event.stopPropagation();
          dropzone.classList.add("is-dragover");
        });
      });
      ["dragleave", "drop"].forEach(function (evtName) {
        dropzone.addEventListener(evtName, function (event) {
          event.preventDefault();
          event.stopPropagation();
          dropzone.classList.remove("is-dragover");
        });
      });
      dropzone.addEventListener("drop", function (event) {
        const files = event.dataTransfer && event.dataTransfer.files;
        if (!files || !files.length) return;
        const file = files[0];
        if (!validateFileSelection(input, file, errorBox)) return;
        try {
          const dt = new DataTransfer();
          dt.items.add(file);
          input.files = dt.files;
        } catch (_err) {
          // Fallback: browsers without DataTransfer constructor rely on browse picker.
        }
        updateName();
      });
    }
  });

  // Target column / positive class selector on dataset detail page.
  const target = document.getElementById("target-column");
  const positive = document.getElementById("positive-label");
  if (target && positive) {
    const positiveField = document.getElementById("positive-label-field");
    const alternativeConfirmation = document.getElementById("alternative-target-confirmation");
    const alternativeCheckbox = document.getElementById("confirm-alternative-target");
    const recommendedTarget = target.dataset.recommendedTarget || "";
    const initialPositive = positive.dataset.initialValue || "";

    function updatePositiveOptions(preserveInitial) {
      positive.replaceChildren();
      const selected = target.options && target.selectedIndex >= 0 ? target.options[target.selectedIndex] : null;
      let classes = [];
      if (selected && selected.dataset && selected.dataset.classes) {
        try {
          classes = JSON.parse(selected.dataset.classes);
        } catch (_error) {
          classes = [];
        }
      }
      const taskType = selected && selected.dataset
        ? (selected.dataset.taskType || "binary_classification")
        : "binary_classification";
      const binaryTask = taskType === "binary_classification";
      if (positiveField) positiveField.hidden = !binaryTask;
      positive.required = binaryTask;
      positive.disabled = !binaryTask;
      if (!binaryTask) positive.value = "";
      [
        "subgroup-column-field",
        "threshold-objective-field",
        "false-positive-cost-field",
        "false-negative-cost-field",
        "scratch-epochs-field"
      ].forEach(function (fieldId) {
        const field = document.getElementById(fieldId);
        if (!field) return;
        field.hidden = !binaryTask;
        const control = field.querySelector("input, select");
        if (control) control.disabled = !binaryTask;
      });
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "Select positive class";
      positive.appendChild(placeholder);
      classes.forEach(function (labelText) {
        const option = document.createElement("option");
        option.value = labelText;
        option.textContent = labelText;
        positive.appendChild(option);
      });
      if (preserveInitial && initialPositive && classes.includes(initialPositive)) {
        positive.value = initialPositive;
      } else if (classes.length === 2) {
        const likelyPositive = classes.find(function (item) {
          return /^(yes|y|true|1|subscribed|success|positive)$/i.test(item);
        });
        if (likelyPositive) positive.value = likelyPositive;
      }
      if (alternativeConfirmation && recommendedTarget) {
        const isAlternative = binaryTask && Boolean(target.value) && target.value !== recommendedTarget;
        alternativeConfirmation.hidden = !isAlternative;
        if (alternativeCheckbox) {
          alternativeCheckbox.required = isAlternative;
          if (!isAlternative) alternativeCheckbox.checked = false;
        }
      }
    }

    target.addEventListener("change", function () { updatePositiveOptions(false); });
    updatePositiveOptions(true);
  }

  // Prediction form mode toggle (schema-driven HTML form vs raw JSON) + live JSON check.
  const modeInput = document.getElementById("predict-input-mode");
  const modeTabs = document.querySelectorAll("[data-predict-mode]");
  const formPanel = document.getElementById("predict-form-fields");
  const jsonPanel = document.getElementById("predict-json-fields");
  const jsonArea = document.getElementById("record-json-input");
  const jsonError = document.getElementById("json-validation-error");
  const resetBtn = document.getElementById("reset-json-btn");

  if (modeInput && formPanel && jsonPanel && modeTabs.length) {
    function setMode(mode) {
      modeInput.value = mode;
      const isJson = mode === "json";
      formPanel.hidden = isJson;
      jsonPanel.hidden = !isJson;
      if (jsonArea) jsonArea.required = isJson;
      modeTabs.forEach(function (btn) {
        btn.setAttribute("aria-pressed", btn.dataset.predictMode === mode ? "true" : "false");
      });
    }
    modeTabs.forEach(function (btn) {
      btn.addEventListener("click", function () {
        setMode(btn.dataset.predictMode || "form");
      });
    });
    setMode(modeInput.value || "form");
  }

  if (jsonArea && jsonError) {
    const originalJson = jsonArea.value;
    jsonArea.addEventListener("input", function () {
      if (!jsonArea.value.trim()) {
        jsonError.textContent = "";
        return;
      }
      try {
        const parsed = JSON.parse(jsonArea.value);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          jsonError.textContent = "JSON must be an object (e.g. {\"age\": 42}).";
        } else {
          jsonError.textContent = "";
        }
      } catch (err) {
        jsonError.textContent = "Invalid JSON syntax: " + err.message;
      }
    });
    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        jsonArea.value = originalJson;
        jsonError.textContent = "";
      });
    }
  }

  // Real background-job status polling against /api/v1/jobs/<id>.
  const jobPoller = document.getElementById("job-status-root");
  if (jobPoller) {
    const pollUrl = jobPoller.dataset.pollUrl;
    const statusPill = document.getElementById("job-status-pill");
    const progressEl = document.getElementById("job-progress-bar");
    const progressText = document.getElementById("job-progress-text");
    const resultArea = document.getElementById("job-result-area");
    const attemptsText = document.getElementById("job-attempts-text");
    const stageText = document.getElementById("job-stage-text");
    const jobKind = jobPoller.dataset.kind || "";
    const initialStatus = jobPoller.dataset.status;

    function describeJobStage(data) {
      if (data.status === "queued") return "Waiting for an available worker.";
      if (data.status === "succeeded") return "Completed successfully.";
      if (data.status === "failed") return "Training failed. Review the error details below.";
      if (data.status === "cancelled") return "Job cancelled.";
      if (jobKind !== "train") return "Processing background task.";
      const progress = Number(data.progress || 0);
      if (progress < 15) return "Validating target and dataset structure.";
      if (progress < 18) return "Preparing train, validation and test partitions.";
      if (progress < 21) return "Fitting the feature-preparation pipeline.";
      if (progress < 28) return "Transforming the training and evaluation data.";
      if (progress < 50) return "Training NumPy logistic regression.";
      if (progress < 70) return "Training reference logistic regression.";
      if (progress < 90) return "Training random forest and evaluating candidates.";
      if (progress < 100) return "Selecting the champion and saving model artifacts.";
      return "Finishing model report and persistence.";
    }

    if (pollUrl && (initialStatus === "queued" || initialStatus === "running")) {
      let delay = 2000;
      let stopped = false;
      let timer = null;
      const schedule = function () {
        if (!stopped) timer = window.setTimeout(poll, delay);
      };
      const showPollingError = function (message) {
        if (!resultArea) return;
        let notice = resultArea.querySelector("[data-poll-error]");
        if (!notice) {
          notice = document.createElement("p");
          notice.className = "notice warn-notice";
          notice.dataset.pollError = "true";
          resultArea.appendChild(notice);
        }
        notice.textContent = message;
      };
      const poll = function () {
        fetch(pollUrl, { headers: { Accept: "application/json" }, credentials: "same-origin" })
          .then(function (resp) {
            if (resp.status === 401 || resp.status === 403) {
              stopped = true;
              showPollingError("Your session has expired or access was revoked. Sign in again to continue.");
              return null;
            }
            if (resp.status === 404) {
              stopped = true;
              showPollingError("This job is no longer available in your workspace.");
              return null;
            }
            if (!resp.ok) throw new Error("Job status request failed (HTTP " + resp.status + ").");
            return resp.json();
          })
          .then(function (data) {
            if (!data || stopped) return;
            // Clear transient network warnings after a successful status refresh.
            if (resultArea) {
              const notice = resultArea.querySelector("[data-poll-error]");
              if (notice) notice.remove();
            }
            delay = 2000;
            if (statusPill) {
              statusPill.textContent = data.status;
              statusPill.className = "pill status-" + data.status;
            }
            if (progressEl) progressEl.value = data.progress;
            if (progressText) progressText.textContent = data.progress + "%";
            if (attemptsText && data.attempt_count !== undefined && data.max_attempts !== undefined) {
              attemptsText.textContent = data.attempt_count + " / " + data.max_attempts;
            }
            if (stageText) stageText.textContent = describeJobStage(data);
            if (["succeeded", "failed", "cancelled"].includes(data.status)) {
              stopped = true;
              if (resultArea) window.location.reload();
              return;
            }
            schedule();
          })
          .catch(function (error) {
            showPollingError("Could not refresh job status. Retrying automatically.");
            delay = Math.min(delay * 2, 30000);
            schedule();
          });
      };
      schedule();
      window.addEventListener("pagehide", function () {
        stopped = true;
        if (timer !== null) window.clearTimeout(timer);
      }, { once: true });
    }
  }

  // Responsive workspace navigation: no backend state or new route is required.
  const sidebarToggle = document.querySelector("[data-sidebar-toggle]");
  const sidebarClose = document.querySelector("[data-sidebar-close]");
  const appLayout = document.querySelector(".app-layout");

  function closeWorkspaceSidebar() {
    document.body.classList.remove("sidebar-open");
    if (sidebarToggle) {
      sidebarToggle.setAttribute("aria-expanded", "false");
      sidebarToggle.setAttribute("aria-label", "Open workspace navigation");
    }
  }

  if (sidebarToggle && appLayout) {
    const initiallyMobile = window.matchMedia("(max-width: 900px)").matches;
    sidebarToggle.setAttribute("aria-expanded", initiallyMobile ? "false" : "true");
    sidebarToggle.setAttribute("aria-label", initiallyMobile ? "Open workspace navigation" : "Collapse workspace navigation");
    sidebarToggle.addEventListener("click", function () {
      const isMobile = window.matchMedia("(max-width: 900px)").matches;
      if (isMobile) {
        const isOpen = document.body.classList.toggle("sidebar-open");
        sidebarToggle.setAttribute("aria-expanded", isOpen ? "true" : "false");
        sidebarToggle.setAttribute("aria-label", isOpen ? "Close workspace navigation" : "Open workspace navigation");
      } else {
        const isCollapsed = appLayout.classList.toggle("sidebar-collapsed");
        sidebarToggle.setAttribute("aria-expanded", isCollapsed ? "false" : "true");
        sidebarToggle.setAttribute("aria-label", isCollapsed ? "Expand workspace navigation" : "Collapse workspace navigation");
      }
    });
  }

  if (sidebarClose) {
    sidebarClose.addEventListener("click", closeWorkspaceSidebar);
  }

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") closeWorkspaceSidebar();
  });

  window.addEventListener("resize", function () {
    const isMobile = window.matchMedia("(max-width: 900px)").matches;
    if (isMobile && appLayout) appLayout.classList.remove("sidebar-collapsed");
    else closeWorkspaceSidebar();
  });
}());
