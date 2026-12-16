"""JDBC connector: a JDBC source on a virtual appliance; the appliance reads the database (no feed file).
See _sourcetemplate.py for the flow and how credentials are handled.

Works with the databases a client is likely to have: the URL's scheme (jdbc:db2:, jdbc:oracle:, jdbc:sqlserver: ...)
selects the driver class and a connection-test query that is valid for that database, unless the app sets its own.
A driver class that does not belong to the URL's database is refused before anything is created."""
import logging

from common import deep_merge
from connectors import register
from connectors._sourcetemplate import SourceTemplate

# URL scheme -> (driver class, connection-test query valid on that database)
DATABASES = {
    "db2": ("com.ibm.db2.jcc.DB2Driver", "select 1 from sysibm.sysdummy1"),
    "oracle": ("oracle.jdbc.OracleDriver", "select 1 from dual"),
    "sqlserver": ("com.microsoft.sqlserver.jdbc.SQLServerDriver", "select 1"),
    "mysql": ("com.mysql.cj.jdbc.Driver", "select 1"),
    "mariadb": ("org.mariadb.jdbc.Driver", "select 1"),
    "postgresql": ("org.postgresql.Driver", "select 1"),
}


def scheme(url):
    """'db2' for jdbc:db2://host:50000/DB, '' when the URL is not recognisable."""
    parts = str(url or "").split(":")
    return parts[1].lower() if len(parts) > 2 and parts[0].lower() == "jdbc" else ""


@register
class Jdbc(SourceTemplate):
    type = "jdbc"
    templates_key = "jdbcTemplates"
    url_prefix = "jdbc:"

    def template(self, defaults, app):
        name, tpl = super().template(defaults, app)
        db = DATABASES.get(scheme((tpl or {}).get("connectorAttributes", {}).get("url")))
        if tpl and db:  # the app's own values win; otherwise the database's preset beats the client template's default
            own = (app.get(self.type) or {}).get("connectorAttributes") or {}
            attrs = dict(tpl["connectorAttributes"])
            for key, value in zip(("driverClass", "testConnSQL"), db):
                if key not in own:
                    attrs[key] = value
            tpl = deep_merge(tpl, {"connectorAttributes": attrs})
        return name, tpl

    def validate(self, app, defaults):
        errs = super().validate(app, defaults)
        _, tpl = self.template(defaults, app)
        attrs = (tpl or {}).get("connectorAttributes") or {}
        db = DATABASES.get(scheme(attrs.get("url")))
        if db and attrs.get("driverClass") and attrs["driverClass"] != db[0]:
            errs.append(f"jdbc connectorAttributes.driverClass '{attrs['driverClass']}' does not belong to a "
                        f"jdbc:{scheme(attrs['url'])}: URL (expected {db[0]})")
        return errs

    def after_create(self, ob, app, source):
        ob.note("driver_reminder", "  JDBC driver: the driver jar must be uploaded on the source (Connector files) "
                "before the connection works; it is not part of the pipeline", level=logging.WARNING, step="preflight")
