from typing import Annotated, Any, Callable, List, Literal, Optional

from pydantic import Field

from arcanna_mcp_server.common.errors import handle_exceptions
from arcanna_mcp_server.common.http import call
from arcanna_mcp_server.common.scopes import requires_scope

JobId = Annotated[int, Field(description="Numeric id of the job.")]
AutoId = Annotated[str, Field(description="Job-local slot id of the input integration (auto_id in get_job_status"
                                          " components), not the integration's own id.")]
RequestId = Annotated[str, Field(description="Id of the validation run, as returned by submit or history.")]
DecisionPoints = Annotated[List[str], Field(
    description="The decision point set to end up with, not a list of changes: Arcanna derives the changes by"
                " comparing it against the set the job runs today.")]
DecisionPointPreprocessors = Annotated[Optional[dict], Field(
    description="Preprocessor per decision point, keyed by field name: a profile name, or {'integration_id': n} for"
                " a custom code preprocessor. Every key must also be in decision_points. A decision point left out"
                " is trained with default_preprocessor, even when the job uses another one for it.")]
BucketsCutoffDate = Annotated[Optional[str], Field(
    description="Use only buckets whose last entry is newer than this timestamp.")]
Iterations = Annotated[Optional[int], Field(
    description="Train/score rounds per configuration, 1 to 10, which is the number of folds of a k-fold run. More"
                " is steadier and proportionally slower. Omitted, it is 5 for k-fold, 3 for random, 1 for date.")]
SplitStrategy = Annotated[Optional[Literal['random', 'date', 'k-fold']], Field(
    description="How the feedback is split: random picks validation buckets at random, date takes the newest,"
                " k-fold rotates folds. Defaults to k-fold, like the interface.")]


def export_tools() -> List[Callable]:
    return [
        start_job,
        stop_job,
        train_job,
        get_job_status,
        get_job_input_state,
        reset_job_input_state,
        preview_training_config_validation,
        submit_training_config_validation,
        get_training_config_validation,
        list_training_config_validations,
        cancel_training_config_validation,
        resume_training_config_validation,
    ]


@handle_exceptions
@requires_scope('execute:job_operations')
async def start_job(job_id: JobId) -> Any:
    """Start a job's ingestion pipeline.

    Queues the start and returns immediately; check get_job_status to confirm it runs.
    Does NOT train the model, use train_job for that."""
    return await call('POST', f"/api/v2/jobs/{job_id}/start")


@handle_exceptions
@requires_scope('execute:job_operations')
async def stop_job(job_id: JobId) -> Any:
    """Stop a job's ingestion pipeline.

    Events, feedback and the trained model are kept; start_job resumes ingestion."""
    return await call('POST', f"/api/v2/jobs/{job_id}/stop")


@handle_exceptions
@requires_scope('execute:job_operations')
async def train_job(job_id: JobId) -> Any:
    """Retrain a job's model from the approved feedback.

    Asynchronous: returns when training starts, not when it finishes (poll get_job_status, model section).
    Does not affect ingestion. To compare decision point sets without changing the model, use
    submit_training_config_validation instead."""
    return await call('POST', f"/api/v2/jobs/{job_id}/train")


@handle_exceptions
@requires_scope('read:job_metadata')
async def get_job_status(job_id: JobId) -> Any:
    """One-call job health: run state, last error, ingestion counters, pipeline integrations with validity,
    last trained model and feedback counts (including pending approvals).

    Use it first when asked whether a job works. Cheap, reads stored status only; to test an integration's
    connection use check_integration_health."""
    return await call('GET', f"/api/v2/jobs/{job_id}/status")


@handle_exceptions
@requires_scope('read:resources')
async def get_job_input_state(job_id: JobId, auto_id: AutoId) -> Any:
    """Read where one job input resumes ingesting from (its stored read position).

    Returns {} when the input has not ingested yet."""
    return await call('GET', f"/api/v2/jobs/{job_id}/input-state", params={"auto_id": auto_id})


@handle_exceptions
@requires_scope('write:resources')
async def reset_job_input_state(job_id: JobId, auto_id: AutoId) -> Any:
    """Clear one job input's read position so its next run re-reads the source from the beginning.

    Irreversible, and the job will re-ingest events it has already seen. Confirm with the user first."""
    return await call('POST', f"/api/v2/jobs/{job_id}/reset-input-state", params={"auto_id": auto_id})


@handle_exceptions
@requires_scope('read:job_metrics')
async def preview_training_config_validation(
        job_id: JobId,
        decision_points: DecisionPoints,
        decision_point_preprocessors: DecisionPointPreprocessors = None,
        buckets_cutoff_date: BucketsCutoffDate = None,
        iterations: Iterations = None,
        split_strategy: SplitStrategy = None,
) -> Any:
    """Expand a target decision point set into the configurations a run would train, without starting anything.

    Each difference against the job's current set is one change, and every combination of changes is one
    configuration. Returns configurations (pass the ones worth training to submit_training_config_validation),
    configurations_count, models_to_train, warnings, and blockers - conditions that would make the run be
    refused, empty when it can start. Use it to size a run before paying for it."""
    return await call('POST', f"/api/v2/jobs/{job_id}/training-config-validation/configurations", json={
        "selection": {"decision_points": decision_points,
                      "decision_point_preprocessors": decision_point_preprocessors},
        "buckets_cutoff_date": buckets_cutoff_date, "iterations": iterations, "split_strategy": split_strategy})


@handle_exceptions
@requires_scope('execute:job_operations')
async def submit_training_config_validation(
        job_id: JobId,
        configurations: Annotated[List[dict], Field(
            description="The 1 to 15 candidate decision point sets to train, each {name, decision_points,"
                        " decision_point_preprocessors}. Each is scored against the job's current set, which is"
                        " always added as the baseline, so do not repeat it. preview_training_config_validation"
                        " returns them in this shape.")],
        buckets_cutoff_date: BucketsCutoffDate = None,
        iterations: Iterations = None,
        seed: Annotated[Optional[int], Field(description="Fix to make the splits repeatable.")] = None,
        split_strategy: SplitStrategy = None,
        validation_ratio: Annotated[Optional[float], Field(
            description="Fraction of labelled data held back for scoring, used by random and date. Defaults to"
                        " 0.2.")] = None,
) -> Any:
    """Start an offline experiment comparing alternative decision point sets with the job's current one.

    Changes nothing on the job. Returns a request_id at once; the run takes minutes, so poll
    get_training_config_validation. Warnings flag candidates unlikely to be informative. It trains
    (configurations + 1) x iterations models, so preview_training_config_validation first when the
    configurations were derived from a selection."""
    return await call('POST', f"/api/v2/jobs/{job_id}/training-config-validation", json={
        "configurations": configurations, "buckets_cutoff_date": buckets_cutoff_date, "iterations": iterations,
        "seed": seed, "split_strategy": split_strategy, "validation_ratio": validation_ratio})


@handle_exceptions
@requires_scope('read:job_metrics')
async def get_training_config_validation(
        job_id: JobId,
        request_id: Annotated[Optional[str], Field(
            description="Validation run to read. Omit for the job's latest run.")] = None,
) -> Any:
    """Poll a training config validation run: its state and, once finished, the score of every configuration.

    Use list_training_config_validations to find older runs."""
    if request_id is None:
        return await call('GET', f"/api/v2/jobs/{job_id}/training-config-validation")
    return await call('GET', f"/api/v2/jobs/{job_id}/training-config-validation/{request_id}")


@handle_exceptions
@requires_scope('read:job_metrics')
async def list_training_config_validations(
        job_id: JobId,
        size: Annotated[int, Field(description="Runs per page (1-1000).")] = 50,
        page_from: Annotated[int, Field(description="Index of the first run, from 0; add size for next page.")] = 0,
        start_date: Annotated[Optional[str], Field(
            description="Keep only runs submitted at or after this timestamp.")] = None,
        end_date: Annotated[Optional[str], Field(
            description="Keep only runs submitted at or before this timestamp.")] = None,
        decision_points: Annotated[Optional[List[str]], Field(
            description="Keep only runs where a configuration added, removed or re-preprocessed one of these"
                        " decision points. changed_decision_points in the response lists the accepted names.")]
        = None,
) -> Any:
    """Page through the job's past training config validation runs, newest first.

    Each entry carries the whole run except its metrics: settings, progress and candidate configurations. Read
    the scores of one with get_training_config_validation. total counts every run matching the filters, across
    pages, and changed_decision_points lists the values the decision_points filter accepts for this job."""
    return await call('GET', f"/api/v2/jobs/{job_id}/training-config-validation/history", params={
        "size": size, "from": page_from, "start_date": start_date, "end_date": end_date,
        "decision_points": decision_points})


@handle_exceptions
@requires_scope('execute:job_operations')
async def cancel_training_config_validation(job_id: JobId, request_id: RequestId) -> Any:
    """Cancel a running training config validation; the iterations it has not reached are not measured.

    The results produced so far are kept, so resume_training_config_validation can carry it on. A finished run
    is left as is."""
    return await call('POST', f"/api/v2/jobs/{job_id}/training-config-validation/{request_id}/cancel")


@handle_exceptions
@requires_scope('execute:job_operations')
async def resume_training_config_validation(job_id: JobId, request_id: RequestId) -> Any:
    """Carry on a cancelled or failed training config validation from the iterations it did not finish.

    The iterations already measured are kept, and the run reads the same data it started with. If the job's
    feedback changed since it started, the measured iterations are dropped and the run starts over, so every
    configuration is graded on the same buckets. A run that is still going or already finished is refused."""
    return await call('POST', f"/api/v2/jobs/{job_id}/training-config-validation/{request_id}/resume")
