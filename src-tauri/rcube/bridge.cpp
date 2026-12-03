#include "Cube.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <exception>
#include <mutex>
#include <new>
#include <stdexcept>
#include <vector>

struct RcubeMove {
	std::uint8_t face;
	std::uint32_t depth;
	std::int32_t turns;
};

using CancellationCheck = bool (*)(void*);
using ProgressObserver = void (*)(void*, double);
using MoveChunkObserver = bool (*)(void*, const RcubeMove*, std::size_t);
static constexpr std::size_t MoveChunkSize = 16384;
using ProfileClock = std::chrono::steady_clock;

static double elapsedMs(ProfileClock::time_point start)
{
	return std::chrono::duration<double, std::milli>(ProfileClock::now() - start).count();
}

static void reportProgress(void* rawContext, double percent);

struct SolveContext {
	std::vector<RcubeMove> moves;
	CancellationCheck isCancelled;
	void* cancellationContext;
	ProgressObserver reportProgress;
	void* progressContext;
	MoveChunkObserver reportMoves;
	void* movesContext;
	std::size_t moveCount = 0;
	std::uint64_t chunkCallbackNs = 0;
	std::size_t chunkCount = 0;
	double progressOffset = 0.0;
	double progressScale = 1.0;
	double lastReportedProgress = 0.0;
	ProfileClock::time_point solveStartedAt{};
	ProfileClock::time_point fastReadyAt{};
	double fastReadyElapsedMs = 0.0;
	double firstChunkAfterReadyMs = -1.0;
};

static std::mutex scrambleMutex;
static constexpr std::uint32_t MaxNativeCubeSize = 1001;

static void recordMove(void* rawContext, byte face, uint depth, int turns)
{
	auto* context = static_cast<SolveContext*>(rawContext);
	// Cube::Solve emits this sentinel when its fast abstract center sequence is
	// ready. Those exact commutator moves have already been streamed; RCube now
	// replays them internally and continues solving corners/edges.
	if (face == 0xFF && depth == 0 && turns == 0)
	{
		if (context->fastReadyAt != ProfileClock::time_point{}) return;
		context->fastReadyAt = ProfileClock::now();
		context->fastReadyElapsedMs = elapsedMs(context->solveStartedAt);
		context->progressOffset = 0.0;
		context->progressScale = 1.0;
		reportProgress(context, 100.0);
		if (context->reportMoves != nullptr &&
			!context->reportMoves(context->movesContext, nullptr, 0))
		{
			throw std::runtime_error("failed to signal RCube fast-center readiness");
		}
		return;
	}
	// Clock/deadline checks on every emitted turn dominate large N solves.
	// Poll often enough for responsive cancellation without putting a clock
	// read in the per-move hot path.
	if (context->isCancelled != nullptr &&
		(context->moveCount & 0x3FFu) == 0 &&
		context->isCancelled(context->cancellationContext))
	{
		throw CubeSolveCancelled{};
	}
	context->moves.push_back({face, depth, turns});
	++context->moveCount;
	if (context->firstChunkAfterReadyMs < 0.0 &&
		context->fastReadyAt != ProfileClock::time_point{} &&
		context->moves.size() == MoveChunkSize)
	{
		context->firstChunkAfterReadyMs = elapsedMs(context->fastReadyAt);
	}
	if (context->reportMoves != nullptr && context->moves.size() == MoveChunkSize)
	{
		const auto callbackStarted = ProfileClock::now();
		if (!context->reportMoves(context->movesContext, context->moves.data(), context->moves.size()))
		{
			throw std::runtime_error("failed to stream RCube move chunk");
		}
		context->chunkCallbackNs += static_cast<std::uint64_t>(
			std::chrono::duration_cast<std::chrono::nanoseconds>(ProfileClock::now() - callbackStarted).count());
		++context->chunkCount;
		context->moves.clear();
	}
}

static void reportProgress(void* rawContext, double percent)
{
	auto* context = static_cast<SolveContext*>(rawContext);
	if (context->reportProgress != nullptr)
	{
		if (context->fastReadyAt != ProfileClock::time_point{})
		{
			context->lastReportedProgress = 100.0;
			context->reportProgress(context->progressContext, 100.0);
			return;
		}
		const double scaledProgress =
			context->progressOffset + context->progressScale * percent;
		const double monotonicProgress =
			std::max(context->lastReportedProgress, scaledProgress);
		context->lastReportedProgress = monotonicProgress;
		context->reportProgress(context->progressContext, monotonicProgress);
	}
}

static void setError(char* error, std::size_t capacity, const char* message)
{
	if (error != nullptr && capacity > 0)
	{
		std::snprintf(error, capacity, "%s", message);
	}
}

extern "C" int rcube_solve(
	std::uint32_t size,
	const std::uint8_t* colors,
	std::size_t colorCount,
	CancellationCheck isCancelled,
	void* cancellationContext,
	ProgressObserver progressObserver,
	void* progressContext,
	MoveChunkObserver moveChunkObserver,
	void* moveChunkContext,
		bool useFastCenterReplay,
	double* handoffElapsedMs,
	RcubeMove** outputMoves,
	std::size_t* outputCount,
	char* error,
	std::size_t errorCapacity)
{
	if (outputMoves == nullptr || outputCount == nullptr)
	{
		setError(error, errorCapacity, "missing output buffer");
		return 1;
	}
	*outputMoves = nullptr;
	*outputCount = 0;
	if (handoffElapsedMs != nullptr) *handoffElapsedMs = 0.0;

	if (size < 4 || size > MaxNativeCubeSize || colors == nullptr ||
		colorCount != static_cast<std::size_t>(6) * size * size)
	{
		setError(error, errorCapacity, "RCube supports a complete 4x4 through 1001x1001 sticker state");
		return 1;
	}

	try
	{
		const auto constructionStarted = ProfileClock::now();
		Cube cube(static_cast<uint>(size));
		cube.MovesPerFrame = 0;
		const double constructionMs = elapsedMs(constructionStarted);

		// Cube Solver order: U,D,F,B,L,R. RCube order: F,R,B,L,U,D.
		static constexpr std::uint8_t inputFaceForRcubeFace[6] = {2, 5, 3, 4, 0, 1};
		// Cube Solver colors: W,Y,G,B,O,R. RCube uses its solved face IDs.
		static constexpr std::uint8_t rcubeColorForInputColor[6] = {4, 5, 0, 2, 3, 1};
		const std::size_t faceArea = static_cast<std::size_t>(size) * size;
		const auto importColors = [&](Cube& target)
		{
			for (std::uint8_t face = 0; face < 6; ++face)
			{
				const std::size_t inputFace = inputFaceForRcubeFace[face];
				for (std::uint32_t row = 0; row < size; ++row)
				{
					for (std::uint32_t col = 0; col < size; ++col)
					{
						const auto inputRow = size - 1 - row;
						const auto color = colors[inputFace * faceArea + inputRow * size + col];
						target.faces[face].SetRC(row, col, rcubeColorForInputColor[color]);
					}
				}
			}
		};

		for (std::size_t i = 0; i < colorCount; ++i)
		{
			if (colors[i] >= 6)
			{
				setError(error, errorCapacity, "sticker color index is out of range");
				return 1;
			}
		}

		const auto importStarted = ProfileClock::now();
		importColors(cube);
		const double importMs = elapsedMs(importStarted);

		SolveContext context{{}, isCancelled, cancellationContext, progressObserver, progressContext,
			moveChunkObserver, moveChunkContext};
		cube.SetMoveObserver(recordMove, &context);
		cube.SetCancellationObserver(isCancelled, cancellationContext);
		if (useFastCenterReplay)
		{
			cube.SetFastCenterReplay(true);
		}
		cube.SetProgressObserver(reportProgress, &context);
		const auto solveStarted = ProfileClock::now();
		context.solveStartedAt = solveStarted;
		cube.Solve();
		const double solveMs = elapsedMs(solveStarted);
		cube.SetMoveObserver(nullptr, nullptr);
		cube.SetProgressObserver(nullptr, nullptr);
		if (handoffElapsedMs != nullptr)
			*handoffElapsedMs = context.fastReadyElapsedMs;

		if (!cube.IsCubeSolved())
		{
			setError(error, errorCapacity, "RCube finished without solving the cube");
			return 1;
		}
		if (context.reportMoves != nullptr && !context.moves.empty())
		{
			const auto callbackStarted = ProfileClock::now();
			if (!context.reportMoves(context.movesContext, context.moves.data(), context.moves.size()))
			{
				throw std::runtime_error("failed to stream RCube move chunk");
			}
			context.chunkCallbackNs += static_cast<std::uint64_t>(
				std::chrono::duration_cast<std::chrono::nanoseconds>(ProfileClock::now() - callbackStarted).count());
			++context.chunkCount;
			context.moves.clear();
		}
		reportProgress(&context, 100.0);
		if (std::getenv("RCUBE_PROFILE") != nullptr)
		{
			const auto& profile = cube.Profile;
			const double sparseMs = profile.centerSparseNs / 1'000'000.0;
			const double supportMs = profile.centerSupportNs / 1'000'000.0;
			std::fprintf(stderr,
				"RCUBE_PROFILE n=%u construct_ms=%.1f import_ms=%.1f fast_ready_ms=%.1f solve_ms=%.1f "
				"align_ms=%.1f centers_ms=%.1f center_scan_ms=%.1f sparse_ms=%.1f "
				"sparse_non_support_ms=%.1f support_ms=%.1f candidates_ms=%.1f "
				"destinations_ms=%.1f validation_ms=%.1f data_ms=%.1f record_ms=%.1f "
				"deferred_replay_ms=%.1f "
				"corners_ms=%.1f edges_ms=%.1f solve_other_ms=%.1f "
				"sparse_calls=%llu support_cache_misses=%llu deferred_moves=%llu "
				"stream_chunks=%zu stream_callback_ms=%.1f first_chunk_after_ready_ms=%.1f\n",
			size, constructionMs, importMs, context.fastReadyElapsedMs, solveMs,
				profile.alignNs / 1'000'000.0, profile.centerNs / 1'000'000.0,
				profile.centerScanNs / 1'000'000.0, sparseMs, sparseMs - supportMs,
				supportMs, profile.centerCandidateNs / 1'000'000.0,
				profile.centerDestinationNs / 1'000'000.0,
				profile.centerValidationNs / 1'000'000.0,
				profile.centerDataNs / 1'000'000.0,
				profile.centerRecordNs / 1'000'000.0,
				profile.deferredReplayNs / 1'000'000.0,
				profile.cornerNs / 1'000'000.0, profile.edgeNs / 1'000'000.0,
				solveMs - (profile.alignNs + profile.centerNs + profile.deferredReplayNs +
					profile.cornerNs + profile.edgeNs) / 1'000'000.0,
				static_cast<unsigned long long>(profile.sparseCalls),
				static_cast<unsigned long long>(profile.supportCacheMisses),
				static_cast<unsigned long long>(profile.deferredMoveCount),
				context.chunkCount, context.chunkCallbackNs / 1'000'000.0,
				context.firstChunkAfterReadyMs);
		}

		if (context.reportMoves == nullptr && !context.moves.empty())
		{
			auto* result = new RcubeMove[context.moves.size()];
			std::copy(context.moves.begin(), context.moves.end(), result);
			*outputMoves = result;
		}
		*outputCount = context.moveCount;
		return 0;
	}
	catch (const CubeSolveCancelled&)
	{
		setError(error, errorCapacity, "solve cancelled or timed out");
		return 2;
	}
	catch (const std::bad_alloc&)
	{
		setError(error, errorCapacity, "RCube ran out of memory");
		return 1;
	}
	catch (const std::exception& exception)
	{
		setError(error, errorCapacity, exception.what());
		return 1;
	}
	catch (...)
	{
		setError(error, errorCapacity, "RCube failed with an unknown error");
		return 1;
	}
}

extern "C" int rcube_scramble(
	std::uint32_t size,
	std::int32_t seed,
	RcubeMove** outputMoves,
	std::size_t* outputCount,
	char* error,
	std::size_t errorCapacity)
{
	if (outputMoves == nullptr || outputCount == nullptr)
	{
		setError(error, errorCapacity, "missing output buffer");
		return 1;
	}
	*outputMoves = nullptr;
	*outputCount = 0;

	if (size < 4 || size > MaxNativeCubeSize)
	{
		setError(error, errorCapacity, "RCube supports scrambling 4x4 through 1001x1001");
		return 1;
	}

	try
	{
		Cube cube(static_cast<uint>(size));
		cube.MovesPerFrame = 0;
		SolveContext context{{}, nullptr, nullptr, nullptr, nullptr};
		cube.SetMoveObserver(recordMove, &context);
		{
			std::lock_guard<std::mutex> lock(scrambleMutex);
			cube.Scramble(seed);
		}
		cube.SetMoveObserver(nullptr, nullptr);

		auto* result = new RcubeMove[context.moves.size()];
		std::copy(context.moves.begin(), context.moves.end(), result);
		*outputMoves = result;
		*outputCount = context.moves.size();
		return 0;
	}
	catch (const std::bad_alloc&)
	{
		setError(error, errorCapacity, "RCube ran out of memory");
		return 1;
	}
	catch (const std::exception& exception)
	{
		setError(error, errorCapacity, exception.what());
		return 1;
	}
	catch (...)
	{
		setError(error, errorCapacity, "RCube failed with an unknown error");
		return 1;
	}
}

extern "C" void rcube_free_moves(RcubeMove* moves)
{
	delete[] moves;
}
