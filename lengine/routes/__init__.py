"""HTTP routes, grouped by area. `lengine.api` owns the app, the database connection and the model
(`core.con`, `core.llm()`, `core.runner`) and includes each router; import `lengine.api`, not these modules.
Paths are written in full (no router prefix) so they can be searched for."""
