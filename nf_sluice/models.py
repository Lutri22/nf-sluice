from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class PipelineIn(BaseModel):
    repo: str
    name: str = ""
    description: str = ""
    default_revision: str = ""
    default_profile: str = ""
    default_params: dict[str, Any] = Field(default_factory=dict)
    extra_config: str = ""


class RunIn(BaseModel):
    pipeline_id: str
    revision: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    profile: str = ""
    extra_config: str = ""
    labels: list[str] = Field(default_factory=list)
    skip_validation: bool = False
    notify_me: bool = False
    preset: str | None = None


class ValidateIn(BaseModel):
    pipeline_id: str
    revision: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    profile: str = ""
    skip: list[str] = Field(default_factory=list)   # params filled in later (e.g. by a bucket trigger)


class PresetIn(BaseModel):
    name: str
    description: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    profile: str = ""
    revision: str = ""


class NotificationsIn(BaseModel):
    slack_webhook: str = ""
    gchat_webhook: str = ""
    email_enabled: bool = False
    recipients: list[str] = Field(default_factory=list)
    events: list[str] = Field(default_factory=lambda: ["failed"])
    notify_launcher: bool = True


class TuningApplyIn(BaseModel):
    config: str


class ResumeIn(BaseModel):
    params: dict[str, Any] | None = None
    profile: str | None = None
    spot: bool | None = None          # e.g. False: resume on standard VMs after spot reclaims


class BudgetIn(BaseModel):
    run_limit: float = Field(0, ge=0)        # USD per run; 0 = no limit
    monthly_limit: float = Field(0, ge=0)    # USD per calendar month; 0 = no limit
    action: str = Field("warn", pattern="^(warn|stop)$")


class ScheduleIn(BaseModel):
    name: str
    pipeline_id: str
    cron: str
    timezone: str = "UTC"
    revision: str = ""
    profile: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    skip_if_running: bool = True
    enabled: bool = True


class CronPreviewIn(BaseModel):
    cron: str
    timezone: str = "UTC"


class TriggerIn(BaseModel):
    name: str
    pipeline_id: str
    watch_uri: str
    pattern: str = "*.fastq.gz"
    mode: str = "batch"               # batch | per_folder
    sentinel: str = ""
    settle_seconds: int = 300
    input_param: str = "input"
    build_samplesheet: bool = True
    samplesheet_extra: dict[str, str] = Field(default_factory=dict)
    revision: str = ""
    profile: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    ignore_existing: bool = True
    enabled: bool = True


class SamplesheetPreviewIn(BaseModel):
    uri: str
    pattern: str = "*.f*q.gz"


class SamplesheetWriteIn(BaseModel):
    rows: list[dict[str, str]]
    extra: dict[str, str] = Field(default_factory=dict)
    columns: list[str] | None = None
    name: str = "samplesheet"


class RoleIn(BaseModel):
    role: str
