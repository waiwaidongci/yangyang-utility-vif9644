"""Input contract for 蒸汽计量通道裁剪."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-utility-vif'
TITLE = '蒸汽计量通道裁剪'
METHOD = '方差膨胀因子筛选'
TEAM = '竹浦蒸汽热网计量服务站'
WORKFLOW = '结算前汇总直读流量、换算流量、管压、供回水温和补水率。重复换算通道放大回归方差，常数通道影响矩阵秩，人工删列也难以追溯。'
DOWNSTREAM = '向差损核对模型发布保留通道、各通道首轮方差膨胀因子与裁剪顺序。'
RESOURCE = 'steam-meter-slices'
SAMPLE_FILE = 'steam-meter-zone6.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'initial_vif'

CHANNELS = ("direct_tph", "corrected_tph", "header_bar", "feed_c", "return_c", "makeup_pct")

# Station batches submit only sufficient statistics: sample count, column sums
# and the symmetric cross-product matrix. The loss group pools them and applies
# the original VIF rule.
STAT_COUNT = 'count'
STAT_SUMS = 'sums'
STAT_CROSS = 'cross'
MAX_STAT_VALUE = 1e12
AGGREGATE_RULE = {
    'inputs': [STAT_COUNT, STAT_SUMS, STAT_CROSS],
    'pooling': 'sum_count_sum_sums_sum_cross_products',
    'columns': list(CHANNELS),
    'vif_rule': 'original_variance_inflation_on_pooled_sufficient_statistics',
    'corrections': 'highest_version_per_station',
    'diagnostics': 'frozen_and_read_back_by_version',
    'serving': 'keep_columns_then_suspend_until_approved_recompute',
    'concurrency': 'batch_row_lock_at_fetch_confirmation',
}


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    direct_tph: float = Field(ge=0, le=90)
    corrected_tph: float = Field(ge=0, le=100)
    header_bar: float = Field(ge=0, le=45)
    feed_c: float = Field(ge=0, le=180)
    return_c: float = Field(ge=0, le=150)
    makeup_pct: float = Field(ge=0, le=100)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    vif_limit: float = Field(5, ge=2, le=15)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
