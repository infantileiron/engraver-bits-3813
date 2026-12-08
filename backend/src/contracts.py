from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=150)
    password: str = Field(min_length=1, max_length=128)


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    options: dict[str, JsonValue] = Field(default_factory=dict, max_length=20)


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["approved", "returned"]
    note: str = Field(min_length=3, max_length=500)


class RetestLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    regrind_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    case_id: str | None = Field(default=None, min_length=1, max_length=150)
    radius_um: float
    chip_um: float
    force_rise_pct: float
    runout_um: float
    verdict: Literal["pass", "fail", "recheck"] | None = None
    measured_at: datetime | None = None
    note: str | None = Field(default=None, max_length=500)


class RetestSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt_id: str | None = Field(default=None, min_length=1, max_length=128)
    station: str | None = Field(default=None, max_length=150)
    shift_code: str | None = Field(default=None, max_length=150)
    samples: list[RetestLine] = Field(min_length=1, max_length=500)


class BoardCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    run_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    target_shift: str | None = Field(default=None, min_length=1, max_length=150)
    cutoff_at: datetime | None = None
    bench_minutes: int | None = Field(default=None, ge=0, le=180)
