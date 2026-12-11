"""Validate SAS configuration from YAML and persist operational state in SQLite."""

from __future__ import annotations

import logging
import sys
import threading
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import structlog
import yaml
from pydantic import BaseModel, Field, field_validator
from sqlitedict import SqliteDict


def configure_logging(
    level: str = "INFO",
    json_logs: bool = False,
    log_file: str = "~/sas_manager.log",
    max_bytes: int = 10 * 1024 * 1024,  # 10 MB
    backup_count: int = 5,
) -> None:
    """
    Configure structlog for the application.
    - Colored console output with custom format
    - JSON file logging with rotation
    - Shared handlers across child loggers
    Args:
        level: Logging level (DEBUG, INFO, WARNING, ERROR)
        json_logs: If True, output JSON logs to console (for production). If False, colored console logs.
        log_file: Path to log file for JSON logging (default: ~/sas_manager.log)
        max_bytes: Maximum size of log file before rotation (default: 10 MB)
        backup_count: Number of backup files to keep (default: 5, creates part0.log through part4.log)
    """

    def reorder_keys(logger, method_name, event_dict):
        """Reorder keys to match console column order: timestamp, level, logger, event, extras."""
        desired_order = ["timestamp", "level", "logger", "event"]
        ordered = {k: event_dict[k] for k in desired_order if k in event_dict}
        # Add any remaining keys
        for k, v in event_dict.items():
            if k not in ordered:
                ordered[k] = v
        return ordered

    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),  # ISO 8601 format
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
        reorder_keys,  # Reorder keys before rendering
    ]
    # Get numeric log level
    log_level = getattr(logging, level, logging.INFO)
    structlog.configure(
        processors=shared_processors
        + [
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        cache_logger_on_first_use=True,
    )

    if json_logs:
        renderer = structlog.processors.JSONRenderer()
    else:
        # Get a default ConsoleRenderer to extract its formatters
        default_renderer = structlog.dev.ConsoleRenderer()

        # Extract the formatters from the default renderer
        default_cols = {col.key: col.formatter for col in default_renderer._columns}

        # Find the default formatter (empty key) or create one
        if "" in default_cols:
            default_formatter = default_cols[""]
        else:
            # Create a default formatter for any extra keys
            default_formatter = structlog.dev.KeyValueColumnFormatter(
                key_style="\033[36m",  # Cyan
                value_style="\033[32m",  # Green
                reset_style="\033[0m",
                value_repr=repr,
            )

        # Build our custom column order using the default formatters
        # Just reordering: timestamp, level, logger, event (instead of timestamp, level, event, logger)
        renderer = structlog.dev.ConsoleRenderer(
            columns=[
                structlog.dev.Column("timestamp", default_cols["timestamp"]),
                structlog.dev.Column("level", default_cols["level"]),
                structlog.dev.Column("logger", default_cols["logger"]),
                structlog.dev.Column("event", default_cols["event"]),
                structlog.dev.Column("", default_formatter),
            ],
        )

    # Console formatter with colored/console renderer
    console_formatter = structlog.stdlib.ProcessorFormatter(
        processor=renderer,
        foreign_pre_chain=shared_processors,
    )

    # File formatter with JSON renderer (sort_keys=False preserves insertion order)
    file_formatter = structlog.stdlib.ProcessorFormatter(
        processor=structlog.processors.JSONRenderer(sort_keys=False),
        foreign_pre_chain=shared_processors,
    )

    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(console_formatter)

    # Rotating file handler with JSON logs
    log_path = Path(log_file).expanduser()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=max_bytes,
        backupCount=backup_count,
    )
    file_handler.setFormatter(file_formatter)

    # Configure root logger with both handlers
    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)

    # Remove any existing handlers to avoid duplicates
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    # Add both console and file handlers
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)


def get_logger(name: str) -> structlog.BoundLogger:
    """
    Get a structlog logger instance.

    The logger uses the configured handlers and exposes trace() as an alias for debug().

    Args:
        name: Logger name (typically __name__ or class name)

    Returns:
        Configured structlog logger with trace() method
    """
    logger = structlog.get_logger(name)

    if not hasattr(logger, "trace"):
        logger.trace = logger.debug

    return logger


class CertificateConfig(BaseModel):
    """Certificate paths configuration."""

    client_cert: str = "~/certs/client-chain.pem"
    client_key: str = "~/certs/client.key"
    server_cert: str = "~/certs/provider-ca.pem"
    # gRPC server identity and CLI trust can use their own CA.
    grpc_server_cert: str | None = None
    server_key: str | None = None
    grpc_ca: str | None = None
    crl_file: str | None = None
    crl_url: str | None = None


class SASEndpointConfig(BaseModel):
    """SAS endpoint configuration."""

    host: str = "localhost"
    port: int = 443


class SpectrumConfig(BaseModel):
    """Spectrum allocation configuration."""

    freq_low: int | None = None
    freq_high: int | None = None
    max_eirp: int | None = None


class FrequencyRangeConfig(BaseModel):
    """A single frequency range with optional low and high bounds."""

    low_frequency: float | None = None
    high_frequency: float | None = None


class PriorityFrequenciesConfig(BaseModel):
    """Priority frequencies configuration with preferred, mandatory, and blacklisted ranges."""

    preferred_frequencies: list[FrequencyRangeConfig] = Field(default_factory=list)
    mandatory_frequencies: list[FrequencyRangeConfig] = Field(default_factory=list)
    blacklisted_frequencies: list[FrequencyRangeConfig] = Field(default_factory=list)


class SASConfig(BaseModel):
    """
    Main SAS Manager configuration model.

    Provides type-safe access to configuration with Pydantic validation.
    """

    # Only a new certificate section gets the starter CRL file. Operators may
    # provide just crl_url when configuring their own certificate section.
    certificates: CertificateConfig = Field(
        default_factory=lambda: CertificateConfig(
            grpc_server_cert="~/certs/grpc-server.pem",
            server_key="~/certs/grpc-server.key",
            grpc_ca="~/certs/grpc-ca.pem",
            crl_file="~/certs/provider.crl.pem",
        )
    )
    # A provider section with a hostname alone retains its HTTPS port.
    sas_endpoint: SASEndpointConfig = Field(
        default_factory=lambda: SASEndpointConfig(port=9000)
    )
    configured_spectrum: SpectrumConfig | None = None
    priority_frequencies: dict[str, PriorityFrequenciesConfig] = Field(
        default_factory=dict
    )

    @field_validator("priority_frequencies", mode="before")
    @classmethod
    def _coerce_priority_frequencies(cls, v):
        """Accept None (from existing YAML configs with 'priority_frequencies: null')."""
        if v is None:
            return {}
        return v

    cbsds: list[dict[str, Any]] = Field(default_factory=list)
    sectors: dict[str, list[str]] = Field(default_factory=dict)
    certs_dir: str | None = None

    class Config:
        extra = "allow"  # Allow extra fields for forward compatibility


class ConfigManager:
    """
    Pydantic-based configuration manager for SAS Manager.

    Handles:
    - Type-safe YAML config file reading/writing
    - Validation via Pydantic models
    - Config subdirectory management
    """

    def __init__(self, config_path: str = "~/sas_config.yaml", create: bool = True):
        """
        Initialize configuration manager.

        Args:
            config_path: Path to YAML config file
            create: Create config file if it doesn't exist
        """
        self.logger = get_logger(__name__)
        self.config_path = Path(config_path).expanduser().resolve()

        # Base directory for SAS Manager files (same dir as config)
        self.base_dir = self.config_path.parent
        self.base_dir.mkdir(parents=True, exist_ok=True)

        # Load or create config
        if self.config_path.exists():
            self._config = self.load()
        elif create:
            self.logger.info(f"Creating new config file at {self.config_path}")
            self._config = SASConfig()
            self.save()
        else:
            raise FileNotFoundError(f"Config file not found: {self.config_path}")

    def load(self) -> SASConfig:
        """Load configuration from YAML file."""
        with self.config_path.open("r") as f:
            data = yaml.safe_load(f) or {}
        config = SASConfig(**data)
        self.logger.debug(f"Loaded config from {self.config_path}")
        return config

    def save(self):
        """Save configuration to YAML file."""
        with self.config_path.open("w") as f:
            # Convert Pydantic model to dict, converting Path objects to strings for YAML
            data = self._config.model_dump(exclude_none=False, mode="json")
            yaml.safe_dump(data, f, default_flow_style=False, sort_keys=False)
        self.logger.debug(f"Saved config to {self.config_path}")

    @property
    def config(self) -> SASConfig:
        """Get configuration model."""
        return self._config

    def get(self, key: str, default: Any = None) -> Any:
        """Get configuration value by key."""
        return getattr(self._config, key, default)

    def set(self, key: str, value: Any):
        """Set configuration value (in memory, call save() to persist)."""
        setattr(self._config, key, value)

    def create_subdirectory(self, key: str, subdir_name: str) -> Path:
        """
        Create a subdirectory in base_dir and store its path in config.

        Args:
            key: Config key to store the path (e.g., "certs_dir")
            subdir_name: Subdirectory name (e.g., "certificates")

        Returns:
            Path to created subdirectory
        """
        subdir = self.base_dir / subdir_name
        subdir.mkdir(parents=True, exist_ok=True)

        # Store in config
        setattr(self._config, key, str(subdir))

        self.logger.debug(f"Created subdirectory: {subdir}")
        return subdir

    @property
    def certs_dir(self) -> Path | None:
        """Get certificates directory."""
        if self._config.certs_dir:
            return Path(self._config.certs_dir)
        return None

    def resolve_cert_path(self, cert_type: str) -> Path:
        """
        Resolve certificate path from configuration.

        Args:
            cert_type: One of 'client_cert', 'client_key', 'server_cert', 'crl_file'

        Returns:
            Resolved Path to certificate file (with ~ expanded)
        """
        configured_path = getattr(self._config.certificates, cert_type, None)
        if configured_path is None:
            raise ValueError(f"Unknown certificate type: {cert_type}")

        return Path(configured_path).expanduser()

    @property
    def state_db_path(self) -> Path:
        """Get path to state database (stored in same dir as config)."""
        return self.base_dir / "state.db"

    def set_config_path(self, config_path: str, create: bool = True):
        """Compatibility: Set config path (reinitialize)."""
        self.__init__(config_path, create)

    def create_config_subdirectory(self, key: str, subdir_name: str) -> Path:
        """Compatibility: Alias for create_subdirectory."""
        return self.create_subdirectory(key, subdir_name)


class State:
    """
    State instance with timestamp.

    Represents a single state value with associated UTC timestamp.
    """

    def __init__(self, value: Any, timestamp: float | None = None):
        self.timestamp: float = timestamp or datetime.now(timezone.utc).timestamp()
        self.value: Any = value

    def __eq__(self, other):
        if isinstance(other, State):
            return self.value == other.value
        return self.value == other

    def __str__(self):
        return f"{self.value=},{self.timestamp=}"

    def __repr__(self):
        return f"State({str(self)})"

    def to_dict(self):
        return {
            "timestamp": self.timestamp,
            "value": self.value,
        }


class StateManager:
    """
    Thread-safe state manager using SqliteDict for persistence.

    Stores state history in the database selected by config_manager.

    Args:
        state_object: Table name for this state object (e.g., "cbsds")
        config_manager: ConfigManager instance providing state_db_path
    """

    def __init__(self, state_object: str, config_manager: ConfigManager):
        self.config_manager = config_manager
        state_db_path = config_manager.state_db_path

        self._db = SqliteDict(
            str(state_db_path),
            tablename=state_object,
            autocommit=False,
        )
        self._lock = threading.Lock()
        self.logger = get_logger(f"StateManager[{state_object}]")

    def set_state(self, value):
        """
        Set the current state for the object.

        Maintains history of states and timestamps.
        """
        _state = State(value)

        if _state != self.current_state() or not self.history():
            self.logger.debug("Saving new state")
            with self._lock, self._db:
                old_val = self._db.get("current", None)

                state_history = self._db.get("history", [])
                state_history.append(_state)

                self._db["previous"] = old_val
                self._db["current"] = _state
                self._db["history"] = state_history

                self._db.commit()

    def current_state(self, *, default=None) -> Any:
        """
        Return the current state value.

        Args:
            default: Default value if no current state exists

        Returns:
            Current state value (not State object)
        """
        with self._lock, self._db:
            if "current" in self._db:
                val = self._db["current"]
            else:
                val = State(default)
            return val.value

    def previous_state(self) -> Any:
        """Return the previously set state value."""
        with self._lock, self._db:
            val = self._db.get("previous", None)
            if isinstance(val, State):
                return val.value
            return val

    def history(self) -> list[State]:
        """Return the history of states."""
        with self._lock, self._db:
            return self._db.get("history", [])

    def clear(self):
        """Clear all states for this state object."""
        self.logger.warning(f"Clearing states for state table='{self._db.tablename}'")
        with self._lock, self._db:
            self._db.clear()
            self._db.commit()

    @staticmethod
    def clear_database(config_manager: ConfigManager):
        """Clear the entire state database file."""
        state_db_path = config_manager.state_db_path
        if state_db_path.is_file():
            state_db_path.unlink(missing_ok=True)

    @staticmethod
    def get_state_objects(config_manager: ConfigManager) -> list[str]:
        """Get list of all state object tables in database."""
        state_db_path = config_manager.state_db_path
        if not state_db_path.is_file():
            return []
        return SqliteDict.get_tablenames(str(state_db_path))
