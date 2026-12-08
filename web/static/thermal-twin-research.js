(() => {
  const main = document.querySelector("main");
  if (!main) return;

  const panel = document.createElement("section");
  panel.className = "instrument";
  panel.id = "thermal-twin-research";
  const heading = document.createElement("h2");
  heading.textContent = "Thermal digital twin research";
  panel.append(heading);
  const status = document.createElement("p");
  status.className = "caption";
  status.setAttribute("role", "status");
  status.textContent = "Loading measured state and replay evidence.";
  panel.append(status);

  const battery = document.getElementById("thermal-twin");
  if (battery) battery.after(panel);
  else main.append(panel);

  const degrees = (value, places = 2) => Number.isFinite(value) ? value.toFixed(places) + " °F" : "—";
  function text(container, tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    container.append(node);
    return node;
  }

  function showCase(experiment) {
    const detail = document.createElement("details");
    const label = experiment.regime.replaceAll("_", " ");
    text(detail, "summary", label + " · " + experiment.status.replaceAll("_", " "));
    text(detail, "p", "Generation " + experiment.generation.slice(0, 12) +
      " · " + experiment.visits + " historical recovery sessions");
    if (experiment.physical_model) {
      text(detail, "p", "Selected research structure " + experiment.physical_model +
        " · " + experiment.searches + " network and filter fits");
    }

    const table = document.createElement("table");
    text(table, "caption", "Chronological holdout MAE and empirical interval coverage");
    const labels = ["Minutes", "Visits", "Persistence", "Recovery form", "Twin", "Neural residual", "Ensemble", "Coverage"];
    const head = table.createTHead().insertRow();
    labels.forEach(label => text(head, "th", label).scope = "col");
    const body = table.createTBody();
    for (const [horizon, result] of Object.entries(experiment.horizons || {})) {
      const row = body.insertRow();
      const models = result.metrics || {};
      for (const value of [horizon, result.holdout, degrees(models.persistence?.mae_f),
        degrees(models.recovery_form?.mae_f), degrees(models[experiment.physical_model]?.mae_f),
        degrees(models.neural_residual?.mae_f), degrees(result.ensemble?.mae_f),
        Number.isFinite(result.observed_holdout_coverage) ?
          Math.round(100 * result.observed_holdout_coverage) + "%" : "—"]) {
        text(row, "td", String(value));
      }
    }
    if (body.rows.length) {
      const scroll = document.createElement("div");
      scroll.className = "table-scroll";
      scroll.tabIndex = 0;
      scroll.append(table);
      detail.append(scroll);

      for (const [horizon, result] of Object.entries(experiment.horizons)) {
        if (result.ensemble_members) {
          const weights = Object.entries(result.ensemble_members)
            .filter(([, weight]) => weight > 0)
            .map(([name, weight]) => name.replaceAll("_", " ") + " " + Math.round(weight * 100) + "%");
          text(detail, "p", horizon + " min · " + weights.join(", ") +
            " · empirical error radius " + degrees(result.error_radius_f));
        }
      }
    }
    panel.append(detail);
  }

  fetch("/api/research-lab/platform", {cache: "no-store"})
    .then(response => {
      if (!response.ok) throw new Error("Research endpoint unavailable");
      return response.json();
    }).then(({thermal_twin: twin}) => {
      if (!twin) throw new Error("Thermal twin unavailable");
      status.textContent = twin.state ? "Fresh post-drive shadow estimate." :
        "Waiting for a fresh post-drive observation in a supported regime.";
      if (twin.state) {
        text(panel, "p", "Telemetry pack estimate " + degrees(twin.state.measured_pack_f, 1));
        twin.state.estimated_nodes_f.forEach((value, i) => text(panel, "p",
          (i ? "Inferred thermal node " + i : "Estimated pack state") + " · " + degrees(value, 1)));
        const scenario = twin.state.scenario;
        if (scenario) {
          const sensitivity = document.createElement("details");
          text(sensitivity, "summary", "Conditional simulation · unchanged operating regime");
          text(sensitivity, "p", scenario.samples + " simulated paths. Fraction reaching " +
            degrees(scenario.threshold_f, 0) + " within six hours · " +
            Math.round(scenario.crossing_fraction * 100) + "% in this scenario.");
          if (scenario.minimum_6h_f) {
            text(sensitivity, "p", "Median simulated six-hour minimum · " + degrees(scenario.minimum_6h_f[1]));
          }
          for (const [minutes, [low, median, high]] of Object.entries(scenario.horizons)) {
            text(sensitivity, "p", minutes + " min · " + degrees(median) +
              " median · " + degrees(low) + " to " + degrees(high) + " simulated range");
          }
          for (const [minutes, [, median]] of Object.entries(scenario.charge_continuation_delta_f || {})) {
            text(sensitivity, "p", minutes + " min · " + degrees(median) +
              " simulated difference from continuing Level 1 versus stopping at issue");
          }
          panel.append(sensitivity);
        }
      }
      twin.experiments.forEach(showCase);
      if (twin.signal_availability) {
        const availability = document.createElement("details");
        text(availability, "summary", "Verified telemetry signal availability");
        text(availability, "p", "Valid observations in the bounded sample by source.");
        for (const [name, signal] of Object.entries(twin.signal_availability.signals)) {
          const counts = Object.entries(signal.sources).map(([source, stats]) =>
            source.replace("tessie_", "").replaceAll("_", " ") + " " + stats.observations + "/" + stats.source_rows);
          text(availability, "p", name.replaceAll("_", " ") + " (" + signal.unit + ") · " +
            (counts.length ? counts.join(", ") : "No valid sample"));
        }
        panel.append(availability);
      }
      if (twin.prospective?.length) {
        const measured = document.createElement("details");
        text(measured, "summary", "Prospectively measured shadow outcomes");
        twin.prospective.forEach(item => text(measured, "p",
          item.generation.slice(0, 12) + " · " + item.regime.replaceAll("_", " ") + " · " +
          item.horizon_minutes + " min · " + item.visits + " visits · twin MAE " + degrees(item.twin_mae_f) +
          " · persistence MAE " + degrees(item.persistence_mae_f)));
        panel.append(measured);
      }
      if (twin.matched_prospective?.length) {
        const comparisons = document.createElement("details");
        text(comparisons, "summary", "Matched prospective model comparisons");
        for (const item of twin.matched_prospective) {
          const coverage = item.observed_coverage == null ? "" :
            " · interval coverage " + Math.round(item.observed_coverage * 100) + "%";
          text(comparisons, "p", item.family.replaceAll("_", " ") + " · " +
            item.regime.replaceAll("_", " ") + " · " + item.horizon_minutes + " min · " +
            item.visits + " visits · MAE " + degrees(item.mae_f) +
            " · paired RC MAE " + degrees(item.twin_matched_mae_f) + coverage);
        }
        panel.append(comparisons);
      }
      if (twin.prospective_review?.length) {
        const review = document.createElement("details");
        text(review, "summary", "Prospective qualification review");
        for (const item of twin.prospective_review) {
          text(review, "p", item.family.replaceAll("_", " ") + " · " +
            item.regime.replaceAll("_", " ") + " · " + item.horizon_minutes + " min · " +
            item.ambient_band.replaceAll("_", " ") + " · " + item.sessions + "/" +
            item.required_sessions + " sessions · " + item.days + "/" + item.required_days +
            " days · " + item.status.replaceAll("_", " "));
        }
        panel.append(review);
      }
    }).catch(() => { status.textContent = "Thermal twin research evidence is temporarily unavailable."; });
})();
