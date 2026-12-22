const FACTORS = [
  {
    name: "Games",
    detail: "A blank week scores 0. A double gameweek adds up both games.",
  },
  {
    name: "Chance",
    detail: "FPL's chance of playing. An unavailable player scores 0.",
  },
  {
    name: "Minutes",
    detail:
      "How often a player has started their club's last six games, and how long they stay on. Someone with no minutes this season scores 0.",
  },
  {
    name: "Opponent",
    detail:
      "Expected goals for and against both clubs, with an edge for the home side. It moves goals, assists, clean sheets, saves and bonus.",
  },
] as const;

const PARTS = [
  { name: "Appearance", detail: "1 point for playing, 2 for an hour or more." },
  {
    name: "Goals and assists",
    detail:
      "Expected goals and assists per 90, pulled toward the position average until a player has played enough. Penalty takers start higher.",
  },
  {
    name: "Clean sheets",
    detail: "The chance of conceding none, less the points lost for goals conceded at the back.",
  },
  { name: "Saves", detail: "Goalkeepers only, 1 point for every 3." },
  {
    name: "Defensive work",
    detail: "How often a player has reached the tackles and clearances mark in recent starts.",
  },
  { name: "Bonus", detail: "The bonus rate this season, raised or lowered by the fixture." },
  { name: "Cards", detail: "A small average deduction for the position." },
] as const;

export function ProjectionMethod() {
  return (
    <section className="proj-method" aria-labelledby="proj-method-title">
      <h2 id="proj-method-title" className="proj-title">
        How a projected point is made
      </h2>
      <p className="proj-lead">
        Projected points follow the FPL scoring rules. Projected-point leaders cover the next gameweek.
        Differentials total the next three. Price, ownership and transfers play no part.
      </p>

      <div className="proj-body">
        <div>
          <h3 className="proj-subhead">What sets the size</h3>
          <dl className="proj-factors">
            {FACTORS.map((factor) => (
              <div key={factor.name}>
                <dt>{factor.name}</dt>
                <dd>{factor.detail}</dd>
              </div>
            ))}
          </dl>
        </div>

        <div>
          <h3 className="proj-subhead">What is added up</h3>
          <dl className="proj-factors is-parts">
            {PARTS.map((part) => (
              <div key={part.name}>
                <dt>{part.name}</dt>
                <dd>{part.detail}</dd>
              </div>
            ))}
          </dl>
          <p className="proj-aside">
            It is an average over many possible games, so even the best players rarely project above 7.
          </p>
        </div>
      </div>
    </section>
  );
}
