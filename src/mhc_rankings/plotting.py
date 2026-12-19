"""Interactive Plotly charts for the rankings page and the team reports."""

from typing import Any, Dict, List, Mapping, Sequence

import plotly.graph_objects as go

from .models import TeamRecord
from .looking_ahead import TeamLookingAhead

PLOT_HEIGHT = 623  # 15% shorter than the previous 733 pixels
FONT_FAMILY = "'Segoe UI', Tahoma, Geneva, Verdana, sans-serif"  # matches the page text
LEGEND_MARGIN_MAX = 150  # pixels kept beside the chart for the legend, at most
# Resize with the window; no toolbar, scroll zoom or double-click reset. Hovering still works.
TEAM_CHART_CONFIG = {"responsive": True, "displayModeBar": False, "scrollZoom": False, "doubleClick": False}

_DASHES = ["solid", "dash", "dashdot", "longdash", "longdashdot", "dot"]
_MARKERS = [
    "circle", "square", "triangle-up", "diamond", "triangle-down", "triangle-left",
    "triangle-right", "pentagon", "star", "hexagon", "hexagon2", "cross", "x",
]
# Used for teams that have no color of their own.
_FALLBACK_COLORS = [
    "#1f77b4", "#aec7e8", "#ff7f0e", "#ffbb78", "#2ca02c", "#98df8a",
    "#d62728", "#ff9896", "#9467bd", "#c5b0d5", "#8c564b", "#c49c94",
    "#e377c2", "#f7b6d2", "#7f7f7f", "#c7c7c7", "#bcbd22", "#dbdb8d",
    "#17becf", "#9edae5",
]


def get_plotly_html(
    weekly_records: Dict[str, List[TeamRecord]],
    teams: List[str],
    title: str,
    ylabel: str,
    metric: str = "rating",
    colors: Mapping[str, str] | None = None,
    include_plotlyjs: bool = True,
    abbreviations: Mapping[str, str] | None = None,
    outlooks: Mapping[str, TeamLookingAhead] | None = None,
    weekly_outlooks: Mapping[str, Mapping[str, tuple[float, float]]] | None = None,
    weekly_projection_labels: Sequence[str] = (),
) -> str:
    """
    Return an interactive line chart of `metric` for every team, with optional projection bands, as an HTML div.

    `colors` maps team name to line color; teams without one get a palette color. Lines also differ
    in dash and marker so teams with similar colors stay distinguishable. The Plotly script is
    loaded from the CDN only when `include_plotlyjs` is true, so a page with several charts loads it once.
    `abbreviations` maps team name to the short name shown in the legend (hovering still shows the full
    name), which lets the legend take less room. The legend lists the leading team first: the highest
    rating, or rank 1 for the "rank" metric.
    `outlooks` draws a single next-week band. `weekly_outlooks` maps each team to ranges keyed by
    `weekly_projection_labels`, allowing a band at every available future checkpoint.
    """
    sorted_weeks = sorted(weekly_records.keys())
    if not sorted_weeks:
        return "<p>No data available for plotting.</p>"

    colors = colors or {}
    labels = {team: (abbreviations or {}).get(team, team) for team in teams}
    range_attribute = {"rating": "rating_range", "rank": "rank_range", "sos": "sos_range"}.get(metric)
    forecast_bounds = {
        team: getattr(outlook, range_attribute)
        for team, outlook in (outlooks or {}).items()
        if range_attribute is not None and outlook.projection_date and getattr(outlook, range_attribute) is not None
    }
    weekly_forecast_bounds = {
        team: {label: bounds[label] for label in weekly_projection_labels if label in bounds}
        for team, bounds in (weekly_outlooks or {}).items()
    }
    all_vals = [getattr(rec, metric) for week_data in weekly_records.values() for rec in week_data]
    all_vals.extend(value for bounds in forecast_bounds.values() for value in bounds)
    all_vals.extend(value for bounds in weekly_forecast_bounds.values() for pair in bounds.values() for value in pair)
    min_y = min(all_vals) if all_vals else 0
    max_y = max(all_vals) if all_vals else 1
    y_padding = (max_y - min_y) * 0.05 if max_y > min_y else 0.1

    if metric == "rank":
        y_range = [max_y + 0.5, 0.5]  # Inverted Y-axis for ranks (1 at top)
        dtick = 1
    else:
        y_range = [min_y - y_padding, max_y + y_padding]
        dtick = None

    final_week = sorted_weeks[-1]
    # The final week's records are already in ranked order, which also sets the legend order.
    final_order = {rec.team: position for position, rec in enumerate(weekly_records[final_week])}
    sorted_teams = sorted(teams, key=lambda team: final_order.get(team, len(final_order)))
    alphabetical_teams = sorted(teams)
    value_format = "%{y}" if metric == "rank" else "%{y:.4f}"

    fig = go.Figure()

    projection_dates = {
        outlook.projection_date
        for outlook in (outlooks or {}).values()
        if range_attribute is not None and outlook.projection_date and getattr(outlook, range_attribute) is not None
    }
    projected_label = None
    forecast_labels = [
        label for label in weekly_projection_labels
        if any(label in bounds for bounds in weekly_forecast_bounds.values())
    ]
    has_weekly_forecast = bool(forecast_labels and final_week in weekly_records)
    if has_weekly_forecast:
        final_values = {rec.team: getattr(rec, metric) for rec in weekly_records[final_week]}
        trace_teams = []
        for team in sorted_teams:
            bounds_by_week = weekly_forecast_bounds.get(team, {})
            team_forecasts = [(label, bounds_by_week[label]) for label in forecast_labels if label in bounds_by_week]
            baseline = final_values.get(team)
            if not team_forecasts or baseline is None:
                continue
            color = colors.get(team, _FALLBACK_COLORS[alphabetical_teams.index(team) % len(_FALLBACK_COLORS)])
            if (
                len(color) != 7
                or not color.startswith("#")
                or any(character not in "0123456789abcdefABCDEF" for character in color[1:])
            ):
                color = _FALLBACK_COLORS[alphabetical_teams.index(team) % len(_FALLBACK_COLORS)]
            red, green, blue = (int(color[index:index + 2], 16) for index in (1, 3, 5))
            fill_color = f"rgba({red},{green},{blue},0.22)"
            x_range = [final_week] + [label for label, _ in team_forecasts]
            high_values = [baseline] + [bounds[1] for _, bounds in team_forecasts]
            low_values = [baseline] + [bounds[0] for _, bounds in team_forecasts]
            customdata = [[baseline, baseline]] + [[bounds[0], bounds[1]] for _, bounds in team_forecasts]
            range_format = ".0f" if metric == "rank" else ".4f"
            fig.add_trace(go.Scatter(
                x=x_range,
                y=high_values,
                mode="lines",
                line=dict(color=color, width=1),
                hoverinfo="skip",
                showlegend=False,
                legendgroup=team,
            ))
            trace_teams.append(team)
            fig.add_trace(go.Scatter(
                x=x_range,
                y=low_values,
                customdata=customdata,
                mode="lines+markers",
                line=dict(color=color, width=1),
                marker=dict(color=color, size=5),
                fill="tonexty",
                fillcolor=fill_color,
                hovertemplate=(
                    f"{labels[team]}: %{{x}}<br>Range %{{customdata[0]:{range_format}}}"
                    f" - %{{customdata[1]:{range_format}}}<extra></extra>"
                ),
                showlegend=False,
                legendgroup=team,
            ))
            trace_teams.append(team)
    elif projection_dates and final_week in weekly_records:
        projected_label = f"Next Week ({sorted(projection_dates)[0]})"
        final_values = {rec.team: getattr(rec, metric) for rec in weekly_records[final_week]}
        trace_teams = []
        for team in sorted_teams:
            bounds = forecast_bounds.get(team)
            baseline = final_values.get(team)
            if bounds is None or baseline is None:
                continue
            color = colors.get(team, _FALLBACK_COLORS[alphabetical_teams.index(team) % len(_FALLBACK_COLORS)])
            if (
                len(color) != 7
                or not color.startswith("#")
                or any(character not in "0123456789abcdefABCDEF" for character in color[1:])
            ):
                color = _FALLBACK_COLORS[alphabetical_teams.index(team) % len(_FALLBACK_COLORS)]
            red, green, blue = (int(color[index:index + 2], 16) for index in (1, 3, 5))
            fill_color = f"rgba({red},{green},{blue},0.22)"
            x_range = [final_week, projected_label]
            low, high = bounds
            fig.add_trace(go.Scatter(
                x=x_range,
                y=[baseline, high],
                mode="lines",
                line=dict(color=color, width=1),
                hoverinfo="skip",
                showlegend=False,
                legendgroup=team,
            ))
            trace_teams.append(team)
            fig.add_trace(go.Scatter(
                x=x_range,
                y=[baseline, low],
                mode="lines",
                line=dict(color=color, width=1),
                fill="tonexty",
                fillcolor=fill_color,
                hoverinfo="skip",
                showlegend=False,
                legendgroup=team,
            ))
            trace_teams.append(team)
    else:
        trace_teams = []

    for team in sorted_teams:
        team_idx = alphabetical_teams.index(team)
        values = [
            next((getattr(rec, metric) for rec in weekly_records[week] if rec.team == team), 0.0)
            for week in sorted_weeks
        ]
        fig.add_trace(go.Scatter(
            x=sorted_weeks,
            y=values,
            mode="lines+markers",
            name=labels[team],
            meta=team,
            hovertemplate=f"%{{meta}}: {value_format}<extra></extra>",
            line=dict(
                width=2,
                color=colors.get(team, _FALLBACK_COLORS[team_idx % len(_FALLBACK_COLORS)]),
                dash=_DASHES[team_idx % len(_DASHES)],
            ),
            marker=dict(symbol=_MARKERS[team_idx % len(_MARKERS)], size=7),
        ))
        trace_teams.append(team)

    # Dropdown menus for filtering teams
    top_6_teams = sorted_teams[:6]
    bottom_6_teams = sorted_teams[6:]

    dropdown_buttons = [
        dict(label="All Teams", method="update", args=[{"visible": [True] * len(trace_teams)}]),
        dict(label="Top 6 Teams", method="update", args=[{"visible": [team in top_6_teams for team in trace_teams]}]),
        dict(label="Bottom 6 Teams", method="update", args=[{"visible": [team in bottom_6_teams for team in trace_teams]}]),
    ]
    for target_team in sorted_teams:
        dropdown_buttons.append(
            dict(label=target_team, method="update", args=[{"visible": [team == target_team for team in trace_teams]}])
        )

    fig.update_layout(
        font=dict(family=FONT_FAMILY),
        xaxis_title="Week",
        yaxis=dict(title=ylabel, range=y_range, dtick=dtick),
        legend_title="Teams",
        hovermode="x unified",
        template="plotly_white",
        updatemenus=[dict(
            type="dropdown",
            direction="down",
            x=0.0,
            xanchor="left",
            y=1.15,
            yanchor="top",
            bgcolor="#f4f6f8",
            bordercolor="#a3aaaf",
            buttons=dropdown_buttons,
        )],
        legend=dict(
            yanchor="top",
            y=0.99,
            xanchor="left",
            x=1.01,
            traceorder="normal",  # Plotly otherwise reverses the legend when filled range traces exist
            itemclick="toggleothers",  # Clicking a legend item isolates it
            itemdoubleclick="toggle",
        ),
        xaxis=dict(
            type="category",
            categoryorder="array",
            categoryarray=sorted_weeks + (forecast_labels if has_weekly_forecast else ([projected_label] if projected_label else [])),
        ),  # Weeks are labels, not numbers
        margin=dict(r=min(LEGEND_MARGIN_MAX, 60 + 7 * max(map(len, labels.values()))), t=100),
        height=PLOT_HEIGHT,
    )

    config = {
        "responsive": True,
        "toImageButtonOptions": {
            "format": "png",
            "filename": "mhc_plot",
            "height": 800,
            "width": 1200,
            "scale": 2,  # High resolution export
        },
        "displaylogo": False,
    }

    return fig.to_html(
        full_html=False,
        include_plotlyjs="cdn" if include_plotlyjs else False,
        config=config,
    )


def get_team_gd_plot_html(team_logs: List[Dict[str, Any]], team_name: str) -> str:
    """Return a bar chart of one team's goal differential in each game as an HTML div."""
    if not team_logs:
        return "<p>No data available.</p>"

    dates = [log["date"] for log in team_logs]
    gds = [log["gd"] for log in team_logs]
    opponents = [log["opponent"] for log in team_logs]
    colors = ["#2ca02c" if gd > 0 else "#d62728" if gd < 0 else "#7f7f7f" for gd in gds]

    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=dates,
        y=gds,
        marker_color=colors,
        text=gds,
        textposition="auto",
        hoverinfo="text",
        hovertext=[f"vs {opp}<br>GD: {gd}" for opp, gd in zip(opponents, gds)],
    ))
    fig.update_layout(
        title="Goal Differential by Game",
        xaxis_title="Date",
        yaxis_title="Goal Differential",
        template="plotly_white",
        height=280,
        margin=dict(l=50, r=30, t=45, b=40),
        dragmode=False,
        xaxis=dict(type="category", fixedrange=True),
        yaxis=dict(fixedrange=True),
    )
    return fig.to_html(full_html=False, include_plotlyjs=False, config=TEAM_CHART_CONFIG)


def get_team_rating_sos_plot_html(team_logs: List[Dict[str, Any]], team_name: str) -> str:
    """Return a line chart of one team's rating and strength of schedule over time as an HTML div."""
    if not team_logs:
        return "<p>No data available.</p>"

    dates = [log["date"] for log in team_logs]
    ratings = [log["rating_post"] for log in team_logs]
    soses = [log["sos_post"] for log in team_logs]

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=dates,
        y=ratings,
        mode="lines+markers",
        name="Rating",
        line=dict(color="#1f77b4", width=2),
        marker=dict(symbol="circle", size=8),
    ))
    fig.add_trace(go.Scatter(
        x=dates,
        y=soses,
        mode="lines+markers",
        name="SOS",
        line=dict(color="#ff7f0e", width=2, dash="dash"),
        marker=dict(symbol="square", size=8),
    ))

    fig.update_layout(
        title="Rating and Strength of Schedule",
        xaxis_title="Date",
        yaxis_title="Value",
        template="plotly_white",
        height=280,
        margin=dict(l=50, r=30, t=45, b=40),
        dragmode=False,
        xaxis=dict(type="category", fixedrange=True),
        yaxis=dict(range=[0, 1], fixedrange=True),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1, itemclick=False, itemdoubleclick=False),
    )
    return fig.to_html(full_html=False, include_plotlyjs=False, config=TEAM_CHART_CONFIG)
