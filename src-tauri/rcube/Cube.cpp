#include "Cube.h"
#include <algorithm>
#include <cstdlib>
#include <iostream>
#include <fstream>
#include <cstdio>
#include <chrono>
#include <math.h>
#include <cstring>
#include <memory>
#include <array>
#include <cstdint>
#include <vector>
#include <stdexcept>

namespace
{
using ProfileClock = std::chrono::steady_clock;

uint64_t profileElapsedNs(ProfileClock::time_point start)
{
	return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
		ProfileClock::now() - start).count());
}
}

void Cube::SetMoveObserver(CubeMoveObserver observer, void* context)
{
	moveObserver = observer;
	moveObserverContext = context;
}

void Cube::SetProgressObserver(CubeProgressObserver observer, void* context)
{
	progressObserver = observer;
	progressObserverContext = context;
	lastReportedProgressTenths = -1;
	ReportSolveProgress();
}

void Cube::SetCancellationObserver(CubeCancellationCheck observer, void* context)
{
	cancellationCheck = observer;
	cancellationContext = context;
}

void Cube::SetFastCenterReplay(bool enabled)
{
	fastCenterReplay = enabled;
}

void Cube::StartCenterOnlyTracking()
{
	for (byte face = 0; face < 6; ++face)
	{
		centerTrackingInitialOrientations[face] = faces[face].orientation;
		centerTrackingInitialFaceData[face].assign(
			faces[face].data,
			faces[face].data + faces[face].DataSize);
	}
	deferredCenterMoves.clear();
	centerOnlyTracking = true;
}

void Cube::FlushDeferredCenterMoves()
{
	if (!centerOnlyTracking)
	{
		return;
	}

	std::array<int, 6> finalOrientations{};
	for (byte face = 0; face < 6; ++face)
	{
		if (!fastCenterReplay) finalOrientations[face] = faces[face].orientation;
		faces[face].orientation = centerTrackingInitialOrientations[face];
	}

	const auto replayStarted = ProfileClock::now();
	Profile.deferredMoveCount += deferredCenterMoves.size();
	if (fastCenterReplay)
	{
		// RCube's fast path mutates centers directly. Restore the input to this
		// pass and execute its recorded commutators as real cube moves. This is the
		// postprocessing step that turns the abstract solve into a replayable path.
		const CubeMoveObserver savedMoveObserver = moveObserver;
		void* const savedMoveObserverContext = moveObserverContext;
		const CubeProgressObserver savedProgressObserver = progressObserver;
		void* const savedProgressObserverContext = progressObserverContext;
		const uint64 savedMoveCount = MoveCount;
		moveObserver = nullptr;
		progressObserver = nullptr;
		centerOnlyTracking = false;
		for (byte face = 0; face < 6; ++face)
		{
			std::copy(
				centerTrackingInitialFaceData[face].begin(),
				centerTrackingInitialFaceData[face].end(),
				faces[face].data);
			faces[face].orientation = centerTrackingInitialOrientations[face];
		}
		const std::size_t replayCount = deferredCenterMoves.size();
		const std::size_t progressInterval = std::max<std::size_t>(1, replayCount / 500);
		for (std::size_t index = 0; index < replayCount; ++index)
		{
			if ((index & 0x3FFu) == 0 &&
				cancellationCheck != nullptr &&
				cancellationCheck(cancellationContext))
			{
				throw CubeSolveCancelled{};
			}
			const DeferredMove& move = deferredCenterMoves[index];
			Move(move.face, move.depth, move.turns);
			if (savedProgressObserver != nullptr &&
				((index + 1) % progressInterval == 0 || index + 1 == replayCount))
			{
				const double fraction = static_cast<double>(index + 1) /
					static_cast<double>(replayCount);
				const double progress = 70.0 + fraction * 5.0;
				lastReportedProgressTenths = std::max(
					lastReportedProgressTenths,
					static_cast<int>(progress * 10.0));
				savedProgressObserver(savedProgressObserverContext, progress);
			}
		}
		if (cancellationCheck != nullptr && cancellationCheck(cancellationContext))
		{
			throw CubeSolveCancelled{};
		}
		MoveCount = savedMoveCount;
		moveObserver = savedMoveObserver;
		moveObserverContext = savedMoveObserverContext;
		progressObserver = savedProgressObserver;
		progressObserverContext = savedProgressObserverContext;
		deferredCenterMoves.clear();
		centerOnlyTracking = false;
		Profile.deferredReplayNs += profileElapsedNs(replayStarted);
		return;
	}
	for (std::size_t index = 0; index < deferredCenterMoves.size(); ++index)
	{
		if ((index & 0x3FFu) == 0 &&
			cancellationCheck != nullptr &&
			cancellationCheck(cancellationContext))
		{
			throw CubeSolveCancelled{};
		}
		const DeferredMove& move = deferredCenterMoves[index];
		MoveNonCenters(move.face, move.depth, move.turns);
	}
	if (cancellationCheck != nullptr && cancellationCheck(cancellationContext))
	{
		throw CubeSolveCancelled{};
	}
	Profile.deferredReplayNs += profileElapsedNs(replayStarted);

	bool orientationMatches = true;
	for (byte face = 0; face < 6; ++face)
	{
		orientationMatches = orientationMatches &&
			faces[face].orientation == finalOrientations[face];
		faces[face].orientation = finalOrientations[face];
	}
	centerOnlyTracking = false;
	deferredCenterMoves.clear();
	if (!orientationMatches)
	{
		throw std::runtime_error("deferred RCube move replay changed face orientation");
	}
}

bool Cube::CentersSolved() const
{
	return CenterMismatchCount() == 0;
}

uint64 Cube::CenterMismatchCount() const
{
	uint64 mismatches = 0;
	for (byte face = 0; face < 6; ++face)
	{
		for (uint row = 1; row < R1; ++row)
		{
			for (uint column = 1; column < R1; ++column)
			{
				if (faces[face].GetRC(row, column) != face) ++mismatches;
			}
		}
	}
	return mismatches;
}

void Cube::MoveNonCenters(byte face, uint depth, int turns)
{
	if (face > 5 || depth > R1)
	{
		throw std::runtime_error("invalid deferred RCube move");
	}

	int axis;
	uint index;
	int step;
	switch (face)
	{
	case 0: axis = 2; index = depth; step = turns; break;
	case 1: axis = 0; index = R1 - depth; step = turns; break;
	case 2: axis = 2; index = R1 - depth; step = -turns; break;
	case 3: axis = 0; index = depth; step = -turns; break;
	case 4: axis = 1; index = R1 - depth; step = -turns; break;
	default: axis = 1; index = depth; step = turns; break;
	}

	if (axis == 0)
	{
		if (index == 0) faces[3].RotatefaceCW(-step);
		if (index == R1) faces[1].RotatefaceCW(step);
	}
	else if (axis == 1)
	{
		if (index == 0) faces[5].RotatefaceCW(step);
		if (index == R1) faces[4].RotatefaceCW(-step);
	}
	else
	{
		if (index == 0) faces[0].RotatefaceCW(step);
		if (index == R1) faces[2].RotatefaceCW(-step);
	}

	Face* cycleFaces[4];
	int base[4];
	int delta[4];
	if (axis == 0)
	{
		cycleFaces[0] = &faces[0];
		cycleFaces[1] = &faces[4];
		cycleFaces[2] = &faces[2];
		cycleFaces[3] = &faces[5];
		base[0] = faces[0].GetPos(0, index);
		base[1] = faces[4].GetPos(0, index);
		base[2] = faces[2].GetPos(R1, R1 - index);
		base[3] = faces[5].GetPos(0, index);
		delta[0] = faces[0].GetDelta(3);
		delta[1] = faces[4].GetDelta(3);
		delta[2] = faces[2].GetDelta(1);
		delta[3] = faces[5].GetDelta(3);
	}
	else if (axis == 1)
	{
		cycleFaces[0] = &faces[0];
		cycleFaces[1] = &faces[1];
		cycleFaces[2] = &faces[2];
		cycleFaces[3] = &faces[3];
		base[0] = faces[0].GetPos(index, 0);
		base[1] = faces[1].GetPos(index, 0);
		base[2] = faces[2].GetPos(index, 0);
		base[3] = faces[3].GetPos(index, 0);
		delta[0] = faces[0].GetDelta(0);
		delta[1] = faces[1].GetDelta(0);
		delta[2] = faces[2].GetDelta(0);
		delta[3] = faces[3].GetDelta(0);
	}
	else
	{
		cycleFaces[0] = &faces[1];
		cycleFaces[1] = &faces[5];
		cycleFaces[2] = &faces[3];
		cycleFaces[3] = &faces[4];
		base[0] = faces[1].GetPos(0, index);
		base[1] = faces[5].GetPos(R1 - index, 0);
		base[2] = faces[3].GetPos(R1, R1 - index);
		base[3] = faces[4].GetPos(index, R1);
		delta[0] = faces[1].GetDelta(3);
		delta[1] = faces[5].GetDelta(0);
		delta[2] = faces[3].GetDelta(1);
		delta[3] = faces[4].GetDelta(2);
	}

	const int i0 = (0 - (step & 3)) & 3;
	const int i1 = (1 - (step & 3)) & 3;
	const int i2 = (2 - (step & 3)) & 3;
	const int i3 = (3 - (step & 3)) & 3;
	const auto rotateAt = [&](uint position)
	{
		const int offsets[4] = {
			base[0] + static_cast<int>(position) * delta[0],
			base[1] + static_cast<int>(position) * delta[1],
			base[2] + static_cast<int>(position) * delta[2],
			base[3] + static_cast<int>(position) * delta[3]
		};
		const byte values[4] = {
			cycleFaces[0]->data[offsets[0]],
			cycleFaces[1]->data[offsets[1]],
			cycleFaces[2]->data[offsets[2]],
			cycleFaces[3]->data[offsets[3]]
		};
		cycleFaces[0]->data[offsets[0]] = values[i0];
		cycleFaces[1]->data[offsets[1]] = values[i1];
		cycleFaces[2]->data[offsets[2]] = values[i2];
		cycleFaces[3]->data[offsets[3]] = values[i3];
	};

	if (index == 0 || index == R1)
	{
		for (uint position = 0; position < RowSize; ++position)
		{
			rotateAt(position);
		}
	}
	else
	{
		rotateAt(0);
		rotateAt(R1);
	}
}

//Pairs of edge colors
const byte Cube::EdgeColorMap[24] =
{
	5,2,
	2,3,
	2,4,
	2,1,
	5,1,
	4,1,
	4,3,
	5,3,
	0,5,
	0,1,
	0,4,
	0,3
};

//Parameters for center commutators 
const byte Cube::cmap[30][6] =
{
	{0,1,4,5,3,3},
	{0,2,3,1,0,2},
	{0,3,5,4,1,1},
	{0,4,3,1,0,0},
	{0,5,1,3,2,2},
	{1,0,5,4,1,1},
	{1,2,4,5,3,3},
	{1,3,5,4,1,1},
	{1,4,0,2,0,1},
	{1,5,2,0,2,1},
	{2,0,1,3,0,2},
	{2,1,5,4,1,1},
	{2,3,4,5,3,3},
	{2,4,1,3,0,2},
	{2,5,3,1,2,0},
	{3,0,4,5,3,3},
	{3,1,4,5,3,3},
	{3,2,5,4,1,1},
	{3,4,2,0,0,3},
	{3,5,0,2,2,3},
	{4,0,1,3,2,2},
	{4,1,2,0,3,2},
	{4,2,3,1,0,2},
	{4,3,0,2,1,2},
	{4,5,0,2,1,3},
	{5,0,3,1,0,0},
	{5,1,0,2,3,0},
	{5,2,1,3,2,0},
	{5,3,2,0,1,0},
	{5,4,2,0,1,3}
};

//Corner color definitions
const byte Cube::corners[8][3] =
{
	{4,0,3},
	{4,3,2},
	{4,1,2},
	{4,0,1},
	{5,3,2},
	{5,0,3},
	{5,0,1},
	{5,1,2},
};

//Edge rotation map - used to keep track of edges as the move during the solve
const byte Cube::EdgeRotMap[6][4] =
{
	{8,11,10,9},//F
	{3,4,9,5},	//R
	{0,3,2,1},	//B
	{1,6,11,7},	//L
	{2,5,10,6},	//U
	{0,7,8,4}	//D
};

void Cube::Initalize(uint rsize)
{
	//Size of the cube
	RowSize = rsize;

	//Size - 1 (used to simplify array indexing)
	R1 = RowSize - 1;

	//Mid point = RowSize / 2
	Mid = RowSize >> 1;

	//Is the cube an even or odd size
	IsEven = (RowSize & 0x01) != 0x01;

	//Force memory size to be a power of 2
	int MemSize = (int)pow(2, (ceil(log2(rsize))));

	//Build the faces
	faces = new Face[6];
	for (char i = 0; i < 6; i++)
	{
		faces[i].Initialize(i, RowSize, MemSize);
	}
}
void Cube::Cleanup()
{
	if (faces != nullptr) delete[] faces;
	Reset();
}
void Cube::Scramble(int seed)
{
	uint rnd;
	uint64 scrambleMoveCount = 0;
	const uint64 totalScrambleMoves = (uint64)RowSize * 27;
	auto rotateX = [this](uint index, int step)
	{
		if (moveObserver != nullptr)
			Move(3, index, -step);
		else
			RotateX(index, step);
	};
	auto rotateY = [this](uint index, int step)
	{
		if (moveObserver != nullptr)
			Move(5, index, step);
		else
			RotateY(index, step);
	};
	auto rotateZ = [this](uint index, int step)
	{
		if (moveObserver != nullptr)
			Move(0, index, step);
		else
			RotateZ(index, step);
	};

	if (moveObserver == nullptr)
	{
		printf("\rScrambling moves: %llu/%llu (%.1f%%)",
			scrambleMoveCount,
			totalScrambleMoves,
			100.0 * static_cast<double>(scrambleMoveCount) / static_cast<double>(totalScrambleMoves));
		fflush(stdout);
	}

	auto reportScrambleMove = [&]()
	{
		scrambleMoveCount++;
		if (moveObserver == nullptr &&
			(scrambleMoveCount % 1000 == 0 || scrambleMoveCount == totalScrambleMoves))
		{
			printf("\rScrambling moves: %llu/%llu (%.1f%%)",
				scrambleMoveCount,
				totalScrambleMoves,
				100.0 * static_cast<double>(scrambleMoveCount) / static_cast<double>(totalScrambleMoves));
			fflush(stdout);
		}
	};

	//Do the entire process 3 times
	for (uint r = 0; r < 3; r++)
	{
		srand(seed);

		//Rotate a random slice by a random amount 
		for (uint i = 0; i < 3 * RowSize; i++)
		{
			rnd = rand() % 3;

			if (rnd == 0)
			{
				rotateX(rand() % RowSize, (rand() & 3) + 1);
				reportScrambleMove();
			}
			if (rnd == 1)
			{
				rotateY(rand() % RowSize, (rand() & 3) + 1);
				reportScrambleMove();
			}
			if (rnd == 2)
			{
				rotateZ(rand() % RowSize, (rand() & 3) + 1);
				reportScrambleMove();
			}
		}

		//Force every row and column to rotate atleast once
		for (uint i = 0; i < RowSize; i++)
		{
			rotateX(i, (rand() & 3) + 1);
			reportScrambleMove();
			rotateY(i, (rand() & 3) + 1);
			reportScrambleMove();
			rotateZ(i, (rand() & 3) + 1);
			reportScrambleMove();
		}

		//Rotate a random slice by a random amount 
		for (uint i = 0; i < 3 * RowSize; i++)
		{
			rnd = rand() % 3;

			if (rnd == 0)
			{
				rotateX(rand() % RowSize, (rand() & 3) + 1);
				reportScrambleMove();
			}
			if (rnd == 1)
			{
				rotateY(rand() % RowSize, (rand() & 3) + 1);
				reportScrambleMove();
			}
			if (rnd == 2)
			{
				rotateZ(rand() % RowSize, (rand() & 3) + 1);
				reportScrambleMove();
			}
		}

		seed = (seed + 1) % 0x0FFFFFF;
	}

	if (moveObserver == nullptr)
		printf("\n");
}

void Cube::Solve()
{
	//Keep track of processing time
	ProcessStartTime = std::chrono::high_resolution_clock::now();

	//Cube Size 1 : Trivial case
	if (RowSize == 1)
	{
		CountMoves(1);
		for (byte i = 0; i < 6; ++i) faces[i].SetRC(0, 0, i);
		Stage = 17;
		if (MovesPerFrame > 0)
		{
			PrintMoveProgress(100.0);
			printf("\n");
			fflush(stdout);
		}
		return;
	}

	//Size 2 : Only have to solve corners
	if (RowSize == 2)
	{
		SolveCorners();
		Stage = 17;
		if (MovesPerFrame > 0)
		{
			PrintMoveProgress(100.0);
			printf("\n");
			fflush(stdout);
		}
		return;
	}

	//Odd size cubes need to have their center pieces aligned first
	auto phaseStarted = ProfileClock::now();
	AlignTrueCenters();
	Profile.alignNs += profileElapsedNs(phaseStarted);

	//Stage 0 through 14 (solve centers)
	if (Stage <= 14)
	{
		if (fastCenterReplay)
		{
			constexpr int maxCenterReplayPasses = 2;
			bool centersSolved = false;
			for (int pass = 0; pass < maxCenterReplayPasses; ++pass)
			{
				centerReplayPass = pass;
				fastCenterReplay = pass == 0;
				Stage = 0;
				QState = 0;
				Itteration = 0;
				StartCenterOnlyTracking();
				phaseStarted = ProfileClock::now();
				SolveCenters();
				Profile.centerNs += profileElapsedNs(phaseStarted);
				if (pass == 0 && moveObserver != nullptr)
				{
					// The fast abstract center result is ready. Large-cube clients can
					// begin replay while exact center corrections are reconstructed.
					moveObserver(moveObserverContext, 0xFF, 0, 0);
				}
				FlushDeferredCenterMoves();
				if (CentersSolved())
				{
					centersSolved = true;
					break;
				}
				if (std::getenv("RCUBE_PROFILE") != nullptr)
				{
					std::fprintf(stderr, "RCUBE_PROFILE fast_center_residual=%llu\n",
						static_cast<unsigned long long>(CenterMismatchCount()));
				}
			}
			fastCenterReplay = false;
			if (!centersSolved)
			{
				throw std::runtime_error("fast RCube center replay did not converge after 8 passes");
			}
		}
		else
		{
			if (Stage == 0 && moveObserver != nullptr)
			{
				StartCenterOnlyTracking();
			}
			phaseStarted = ProfileClock::now();
			SolveCenters();
			Profile.centerNs += profileElapsedNs(phaseStarted);
			FlushDeferredCenterMoves();
		}
	}

	//Stage 15 (solve corners)
	if (Stage == 15)
	{
		SaveCubeState();
		phaseStarted = ProfileClock::now();
		SolveCorners();
		Profile.cornerNs += profileElapsedNs(phaseStarted);
	}

	//State 16 (solve edges)
	if (Stage == 16)
	{
		if (IsEven)
		{
			phaseStarted = ProfileClock::now();
			SolveEdgesEven();
			Profile.edgeNs += profileElapsedNs(phaseStarted);
		}
		else
		{
			phaseStarted = ProfileClock::now();
			SolveEdgesOdd();
			if (!this->IsCubeSolved()) SolveEdgesOdd();
			Profile.edgeNs += profileElapsedNs(phaseStarted);
		}
	}

	//Cube is solved
	Stage = 17;
	ReportSolveProgress();
	//Keep track of total hours of processing
	Hours += CurrentProcessDuration();

	if (MovesPerFrame > 0)
	{
		PrintMoveProgress(100.0);
		printf("\n");
		fflush(stdout);
	}
}

void Cube::ReportSolveProgress()
{
	if (progressObserver == nullptr)
	{
		return;
	}

	const double estimate = std::max(0.0, std::min(99.0, EstimatedSolveProgress()));
	const int progressTenths = static_cast<int>(estimate * 10.0);
	if (progressTenths > lastReportedProgressTenths)
	{
		lastReportedProgressTenths = progressTenths;
		progressObserver(progressObserverContext, static_cast<double>(progressTenths) / 10.0);
	}
}

void Cube::PrintMoveProgress(const double estimatedProgress)
{
	const auto elapsedSeconds = static_cast<uint64>(
		std::chrono::duration_cast<std::chrono::seconds>(
			std::chrono::high_resolution_clock::now() - ProcessStartTime).count());
	const uint64 hours = elapsedSeconds / 3600;
	const uint64 minutes = (elapsedSeconds / 60) % 60;
	const uint64 seconds = elapsedSeconds % 60;

	printf("\rMoves: %llu (estimated %.1f%%, elapsed %02llu:%02llu:%02llu)",
		MoveCount, estimatedProgress, hours, minutes, seconds);
	fflush(stdout);
}

double Cube::EstimatedSolveProgress()
{
	if (Stage >= 17)
	{
		return 100.0;
	}

	if (RowSize == 1)
	{
		return 100.0;
	}

	if (RowSize == 2)
	{
		return Stage >= 1 ? 100.0 : 0.0;
	}

	const double centersEnd = 70.0;
	const double cornersEnd = 85.0;

	if (Stage <= 14)
	{
		const double centersStart = centerReplayPass == 0 ? 0.0 : 75.0;
		const double centerProgressEnd = centerReplayPass == 0 ? centersEnd : cornersEnd - 1.0;
		const double centerStage = static_cast<double>(Stage);
		const double rowsPerQuadrant = static_cast<double>(R1 - Mid + 1);
		const double rowProgress = Itteration >= Mid && Itteration <= R1
			? static_cast<double>(Itteration - Mid) / rowsPerQuadrant
			: 0.0;
		const double quadrantProgress = (static_cast<double>(QState) + rowProgress) / 4.0;
		return centersStart + (centerStage + quadrantProgress) / 15.0 *
			(centerProgressEnd - centersStart);
	}

	if (Stage == 15)
	{
		return cornersEnd - 1.0;
	}

	uint solvedEdges = 0;
	for (bool solved : EdgeState)
	{
		if (solved)
		{
			++solvedEdges;
		}
	}

	return cornersEnd + (static_cast<double>(solvedEdges) / 12.0) * (100.0 - cornersEnd);
}

#pragma region Centers

void Cube::SolveCenters()
{
	//Solve each center by 'pushing' pieces to the desired face
	//The stages are used to start the solving from a saved state

	//No need to solve centers for cubes less than size 4
	if (RowSize < 4)
	{
		Stage = 15;
		return;
	}

	//Push R color pieces from F to R
	if (Stage == 0)
	{
		PushCenterPieces(F, R, R);
		Stage++;
	}

	//Stage = 19; return;

	//Push R color pieces from U to R
	if (Stage == 1)
	{
		SaveCubeState();
		PushCenterPieces(U, R, R);
		Stage++;
	}

	//Push R color pieces from B to R
	if (Stage == 2)
	{
		SaveCubeState();
		PushCenterPieces(B, R, R);
		Stage++;
	}

	//Push R color pieces from L to R
	if (Stage == 3)
	{
		SaveCubeState();
		PushCenterPieces(L, R, R);
		Stage++;
	}

	//Push R color pieces from D to R
	if (Stage == 4)
	{
		SaveCubeState();
		PushCenterPieces(D, R, R);
		Stage++;
	}

	//Push L color pieces from U to L
	if (Stage == 5)
	{
		SaveCubeState();
		PushCenterPieces(U, L, L);
		Stage++;
	}

	//Push L color pieces from D to L
	if (Stage == 6)
	{
		SaveCubeState();
		PushCenterPieces(D, L, L);
		Stage++;
	}

	//Push L color pieces from B to L
	if (Stage == 7)
	{
		SaveCubeState();
		PushCenterPieces(B, L, L);
		Stage++;
	}

	//Push L color pieces from F to L
	if (Stage == 8)
	{
		SaveCubeState();
		PushCenterPieces(F, L, L);
		Stage++;
	}

	//Push F color pieces from B to F
	if (Stage == 9)
	{
		SaveCubeState();
		PushCenterPieces(B, F, F);
		Stage++;
	}

	//Push F color pieces from U to F
	if (Stage == 10)
	{
		SaveCubeState();
		PushCenterPieces(U, F, F);
		Stage++;
	}

	//Push F color pieces from D to F
	if (Stage == 11)
	{
		SaveCubeState();
		PushCenterPieces(D, F, F);
		Stage++;
	}

	//Push D color pieces from U to D
	if (Stage == 12)
	{
		SaveCubeState();
		PushCenterPieces(U, D, D);
		Stage++;
	}

	//Push D color pieces from B to D
	if (Stage == 13)
	{
		SaveCubeState();
		PushCenterPieces(B, D, D);
		Stage++;
	}

	//Push U color pieces from B to U
	if (Stage == 14)
	{
		SaveCubeState();
		PushCenterPieces(U, B, B);
		Stage++;
	}
}

//Align the center piece of an odd sized cube
void Cube::AlignTrueCenters()
{
	if (IsEven) return; //skip this step if its an even size cube

	byte q;

	//Find Front Center piece
	for (byte i = 0; i < 6; i++)
	{
		if (faces[i].GetRC(Mid, Mid) == F) q = i;
	}

	//Move Front Center piece to the front
	if (q == U) Move(L, Mid, 1);
	if (q == D) Move(L, Mid, -1);
	if (q == L) Move(U, Mid, -1);
	if (q == R) Move(U, Mid, 1);
	if (q == B) Move(U, Mid, 2);

	//Find Up Center piece
	for (byte i = 0; i < 6; i++)
	{
		if (faces[i].GetRC(Mid, Mid) == U) q = i;
	}

	//Move up to the top
	if (q == D) Move(F, Mid, 2);
	if (q == L) Move(F, Mid, 1);
	if (q == R) Move(F, Mid, -1);
}

//Return true if src and dst faces are opposites
bool Cube::IsOpposite(byte src, byte dst)
{
	if ((src == 0 && dst == 2) || (src == 2 && dst == 0)) return true;
	if ((src == 1 && dst == 3) || (src == 3 && dst == 1)) return true;
	if ((src == 4 && dst == 5) || (src == 5 && dst == 4)) return true;

	return false;
}


//Push center pieces of any color from one face to another using commutators 
void Cube::PushCenterPieces(byte src, byte dst, byte color)
{
	//Lookup table to find commuator parameters
	int map = FindCommutatorMap(src, dst);

	byte srcl = cmap[map][2];			//The face thats 'left' of the src face (in the direction of the destination)
	int sq = -(int)cmap[map][4];		//Quadrant to use on the source face 
	int dq = -(int)cmap[map][5];		//The destination is rotated relative to the source
	int d = 1;

	if (IsOpposite(src, dst)) d = 2;

	auto mstack = std::make_unique<uint[]>(Mid);		//Temporary array to keep track of columns that are being moved
	std::unique_ptr<int[]> positionScratch;
	std::unique_ptr<SparseSlotScratch> sparseSlotScratch;

	uint stkptr = 0;
	uint pieces = 0;
	uint start = Mid;

	//If starting from a save state then set the start point
	if (Itteration > 0) start = Itteration;

	for (int quadrant = QState; quadrant < 4; ++quadrant)
	{
		this->QState = quadrant;

		for (uint r = start; r < R1; ++r)
		{
			this->Itteration = r;

			if (SaveEnabled)
			{
				//Save cube state every 1.0 hours
				if (CurrentProcessDuration() >= 1.0)
				{
					FlushDeferredCenterMoves();
					SaveCubeState();
				}
			}

			while (true)
			{
				pieces = 0;
				stkptr = 0;
				auto scanStarted = ProfileClock::now();
				for (uint c = 1; c < Mid; ++c)
				{
					if (faces[src].GetRCQ(r, c, sq) == color)
					{
						pieces++;
						if (faces[dst].GetRCQ(r, c, dq) != color)
						{
							mstack[stkptr++] = c;
						}
					}
				}
				Profile.centerScanNs += profileElapsedNs(scanStarted);

				//The row is clear - move on
				if (pieces == 0) break;

				//The row is not clear but has no valid moves (rotate the destination face and continue)
				if (stkptr <= 0)
				{
					Move(dst, 0, 1);
					continue;
				}

				if (moveObserver == nullptr || fastCenterReplay)
				{
					OptomizedMovement(mstack.get(), stkptr, r, src, dst, sq, dq);
					if (fastCenterReplay)
					{
						RecordCenterCommutator(srcl, mstack.get(), stkptr, -d, dst, r);
					}
				}
				else
				{
					if (!sparseSlotScratch)
					{
						sparseSlotScratch = std::make_unique<SparseSlotScratch>();
						std::size_t capacity = 1;
						const std::size_t expectedCandidates = static_cast<std::size_t>(RowSize) * 20;
						while (capacity < expectedCandidates * 2) capacity <<= 1;
						sparseSlotScratch->keys.resize(capacity);
						sparseSlotScratch->generations.assign(capacity, 0);
						sparseSlotScratch->selectedLayers.resize(RowSize);
						sparseSlotScratch->middleSupport.reserve(static_cast<std::size_t>(RowSize) * 12);
						sparseSlotScratch->trailingSupport.reserve(static_cast<std::size_t>(RowSize) * 8);
						sparseSlotScratch->trailingPreimage.reserve(static_cast<std::size_t>(RowSize) * 8);
						sparseSlotScratch->candidates.reserve(expectedCandidates);
						sparseSlotScratch->destinations.reserve(expectedCandidates);
						sparseSlotScratch->values.reserve(expectedCandidates);
					}
					auto sparseStarted = ProfileClock::now();
					const bool sparseApplied = MoveCenterCommutatorSparse(
						srcl,
						mstack.get(),
						stkptr,
						-d,
						dst,
						r,
						*sparseSlotScratch);
					Profile.centerSparseNs += profileElapsedNs(sparseStarted);
					++Profile.sparseCalls;
					if (!sparseApplied)
					{
						FlushDeferredCenterMoves();
						if (!positionScratch)
						{
							positionScratch = std::make_unique<int[]>(static_cast<std::size_t>(Mid) * 4);
						}
						MoveCenterSlices(srcl, mstack.get(), stkptr, -d, positionScratch.get());
						Move(dst, 0, 1);
						Move(srcl, r, -d);
						Move(dst, 0, -1);
						MoveCenterSlices(srcl, mstack.get(), stkptr, d, positionScratch.get());
						Move(dst, 0, 1);
						Move(srcl, r, d);
					}
				}
			}
		}

		//reset the start point
		start = Mid;

		//Rotate the src face to prepare for the next quadrant
		Move(src, 0, 1);
	}

	QState = 0;
	Itteration = 0;
}

void Cube::RecordCenterCommutator(
	byte sideFace,
	const uint* depths,
	uint count,
	int turns,
	byte destinationFace,
	uint row)
{
	const auto recordMove = [this](byte face, uint depth, int moveTurns)
	{
		deferredCenterMoves.push_back({
			static_cast<uint16_t>(depth),
			static_cast<int8_t>(moveTurns),
			face
		});
		CountMoves(1);
		moveObserver(moveObserverContext, face, depth, moveTurns);
	};
	for (uint i = 0; i < count; ++i) recordMove(sideFace, depths[i], turns);
	recordMove(destinationFace, 0, 1);
	recordMove(sideFace, row, turns);
	recordMove(destinationFace, 0, -1);
	for (uint i = 0; i < count; ++i) recordMove(sideFace, depths[i], -turns);
	recordMove(destinationFace, 0, 1);
	recordMove(sideFace, row, -turns);
}

void Cube::MoveCenterSlices(
	byte face,
	const uint* depths,
	uint count,
	int turns,
	int* positionScratch)
{
	byte* f0;
	byte* f1;
	byte* f2;
	byte* f3;
	int d0;
	int d1;
	int d2;
	int d3;
	int step;
	int axis;

	switch (face)
	{
	case 0:
		axis = 2;
		step = turns;
		break;
	case 1:
		axis = 0;
		step = turns;
		break;
	case 2:
		axis = 2;
		step = -turns;
		break;
	case 3:
		axis = 0;
		step = -turns;
		break;
	case 4:
		axis = 1;
		step = -turns;
		break;
	case 5:
		axis = 1;
		step = turns;
		break;
	default:
		return;
	}

	switch (axis)
	{
	case 0:
		f0 = faces[0].data;
		f1 = faces[4].data;
		f2 = faces[2].data;
		f3 = faces[5].data;
		d0 = faces[0].GetDelta(3);
		d1 = faces[4].GetDelta(3);
		d2 = faces[2].GetDelta(1);
		d3 = faces[5].GetDelta(3);
		break;
	case 1:
		f0 = faces[0].data;
		f1 = faces[1].data;
		f2 = faces[2].data;
		f3 = faces[3].data;
		d0 = faces[0].GetDelta(0);
		d1 = faces[1].GetDelta(0);
		d2 = faces[2].GetDelta(0);
		d3 = faces[3].GetDelta(0);
		break;
	default:
		f0 = faces[1].data;
		f1 = faces[5].data;
		f2 = faces[3].data;
		f3 = faces[4].data;
		d0 = faces[1].GetDelta(3);
		d1 = faces[5].GetDelta(0);
		d2 = faces[3].GetDelta(1);
		d3 = faces[4].GetDelta(2);
		break;
	}

	for (uint i = 0; i < count; ++i)
	{
		const uint index = (face == 1 || face == 2 || face == 4)
			? R1 - depths[i]
			: depths[i];
		int* p = positionScratch + i * 4;
		if (axis == 0)
		{
			p[0] = faces[0].GetPos(0, index);
			p[1] = faces[4].GetPos(0, index);
			p[2] = faces[2].GetPos(R1, R1 - index);
			p[3] = faces[5].GetPos(0, index);
		}
		else if (axis == 1)
		{
			p[0] = faces[0].GetPos(index, 0);
			p[1] = faces[1].GetPos(index, 0);
			p[2] = faces[2].GetPos(index, 0);
			p[3] = faces[3].GetPos(index, 0);
		}
		else
		{
			p[0] = faces[1].GetPos(0, index);
			p[1] = faces[5].GetPos(R1 - index, 0);
			p[2] = faces[3].GetPos(R1, R1 - index);
			p[3] = faces[4].GetPos(index, R1);
		}

		CountMoves(1);
		if (moveObserver != nullptr)
		{
			moveObserver(moveObserverContext, face, depths[i], turns);
		}
	}

	const int i0 = (0 - (step & 3)) & 3;
	const int i1 = (1 - (step & 3)) & 3;
	const int i2 = (2 - (step & 3)) & 3;
	const int i3 = (3 - (step & 3)) & 3;
	const auto rotateAt = [&](int* p)
	{
		const byte values[4] = {f0[p[0]], f1[p[1]], f2[p[2]], f3[p[3]]};
		f0[p[0]] = values[i0];
		f1[p[1]] = values[i1];
		f2[p[2]] = values[i2];
		f3[p[3]] = values[i3];
		p[0] += d0;
		p[1] += d1;
		p[2] += d2;
		p[3] += d3;
	};
	if (axis == 1)
	{
		for (uint i = 0; i < count; ++i)
		{
			int* p = positionScratch + i * 4;
			for (uint row = 0; row < RowSize; ++row)
			{
				rotateAt(p);
			}
		}
	}
	else
	{
		for (uint row = 0; row < RowSize; ++row)
		{
			for (uint i = 0; i < count; ++i)
			{
				rotateAt(positionScratch + i * 4);
			}
		}
	}
}

bool Cube::MoveCenterCommutatorSparse(
	byte sideFace,
	const uint* depths,
	uint count,
	int turns,
	byte destinationFace,
	uint row,
	SparseSlotScratch& scratch)
{
	struct MoveSpec
	{
		byte face;
		uint depth;
		int turns;
	};
	struct SliceCycle
	{
		byte face[4];
		int base[4];
		int delta[4];
		int step;
	};

	if (sideFace > 5 || destinationFace > 5 || count == 0 || turns == 0)
	{
		return false;
	}
	if (scratch.keys.empty() || scratch.keys.size() != scratch.generations.size())
	{
		return false;
	}
	if (++scratch.generation == 0)
	{
		std::fill(scratch.generations.begin(), scratch.generations.end(), 0);
		scratch.generation = 1;
	}
	const uint32_t generation = scratch.generation;
	const std::size_t hashMask = scratch.keys.size() - 1;
	const auto slotKey = [](uint64_t slot)
	{
		return static_cast<uint32_t>(slot + 1);
	};
	const auto hashIndex = [&hashMask](uint32_t key)
	{
		return (static_cast<std::size_t>(key * 2654435761u)) & hashMask;
	};
	const auto containsSlot = [&scratch, generation, &hashIndex, &slotKey](uint64_t slot)
	{
		const uint32_t key = slotKey(slot);
		std::size_t index = hashIndex(key);
		while (scratch.generations[index] == generation)
		{
			if (scratch.keys[index] == key) return true;
			index = (index + 1) & (scratch.keys.size() - 1);
		}
		return false;
	};

	// Face turns are virtual orientation changes; slice permutations address raw face buffers.
	const auto getOrientations = [this]()
	{
		std::array<int, 6> orientation{};
		for (byte face = 0; face < 6; ++face)
		{
			orientation[face] = faces[face].orientation;
		}
		return orientation;
	};
	const std::array<int, 6> initialOrientations = getOrientations();
	const auto getOrientationCode = [this]()
	{
		uint32_t code = 0;
		for (byte face = 0; face < 6; ++face)
		{
			code |= static_cast<uint32_t>(faces[face].orientation & 3) << (face * 2);
		}
		return code;
	};
	const auto setOrientations = [this](const std::array<int, 6>& orientation)
	{
		for (byte face = 0; face < 6; ++face)
		{
			faces[face].orientation = orientation[face];
		}
	};
	const auto moveAxis = [](byte face)
	{
		return face == 0 || face == 2 ? 2 : face == 1 || face == 3 ? 0 : 1;
	};
	const auto moveIndex = [this](byte face, uint depth)
	{
		return (face == 1 || face == 2 || face == 4) ? R1 - depth : depth;
	};
	const auto updateOrientation = [this](byte face, uint depth, int moveTurns)
	{
		switch (face)
		{
		case 0:
			if (depth == 0) faces[0].RotatefaceCW(moveTurns);
			if (depth == R1) faces[2].RotatefaceCW(-moveTurns);
			break;
		case 1:
			if (depth == R1) faces[3].RotatefaceCW(-moveTurns);
			if (depth == 0) faces[1].RotatefaceCW(moveTurns);
			break;
		case 2:
			if (depth == R1) faces[0].RotatefaceCW(-moveTurns);
			if (depth == 0) faces[2].RotatefaceCW(moveTurns);
			break;
		case 3:
			if (depth == 0) faces[3].RotatefaceCW(moveTurns);
			if (depth == R1) faces[1].RotatefaceCW(-moveTurns);
			break;
		case 4:
			if (depth == R1) faces[5].RotatefaceCW(-moveTurns);
			if (depth == 0) faces[4].RotatefaceCW(moveTurns);
			break;
		case 5:
			if (depth == 0) faces[5].RotatefaceCW(moveTurns);
			if (depth == R1) faces[4].RotatefaceCW(-moveTurns);
			break;
		}
	};
	const auto makeCycle = [this, &moveAxis, &moveIndex](byte face, uint depth, int moveTurns)
	{
		SliceCycle cycle{};
		const int axis = moveAxis(face);
		const uint index = moveIndex(face, depth);
		cycle.step = (face == 2 || face == 3 || face == 4) ? -moveTurns : moveTurns;

		if (axis == 0)
		{
			cycle.face[0] = 0; cycle.face[1] = 4; cycle.face[2] = 2; cycle.face[3] = 5;
			cycle.base[0] = faces[0].GetPos(0, index);
			cycle.base[1] = faces[4].GetPos(0, index);
			cycle.base[2] = faces[2].GetPos(R1, R1 - index);
			cycle.base[3] = faces[5].GetPos(0, index);
			cycle.delta[0] = faces[0].GetDelta(3);
			cycle.delta[1] = faces[4].GetDelta(3);
			cycle.delta[2] = faces[2].GetDelta(1);
			cycle.delta[3] = faces[5].GetDelta(3);
		}
		else if (axis == 1)
		{
			cycle.face[0] = 0; cycle.face[1] = 1; cycle.face[2] = 2; cycle.face[3] = 3;
			cycle.base[0] = faces[0].GetPos(index, 0);
			cycle.base[1] = faces[1].GetPos(index, 0);
			cycle.base[2] = faces[2].GetPos(index, 0);
			cycle.base[3] = faces[3].GetPos(index, 0);
			cycle.delta[0] = faces[0].GetDelta(0);
			cycle.delta[1] = faces[1].GetDelta(0);
			cycle.delta[2] = faces[2].GetDelta(0);
			cycle.delta[3] = faces[3].GetDelta(0);
		}
		else
		{
			cycle.face[0] = 1; cycle.face[1] = 5; cycle.face[2] = 3; cycle.face[3] = 4;
			cycle.base[0] = faces[1].GetPos(0, index);
			cycle.base[1] = faces[5].GetPos(R1 - index, 0);
			cycle.base[2] = faces[3].GetPos(R1, R1 - index);
			cycle.base[3] = faces[4].GetPos(index, R1);
			cycle.delta[0] = faces[1].GetDelta(3);
			cycle.delta[1] = faces[5].GetDelta(0);
			cycle.delta[2] = faces[3].GetDelta(1);
			cycle.delta[3] = faces[4].GetDelta(2);
		}
		return cycle;
	};
	const uint64_t faceDataSize = faces[0].DataSize;
	const uint faceShift = faces[0].BS * 2;
	const uint64_t faceMask = faceDataSize - 1;
	const auto encode = [faceShift](byte face, int offset)
	{
		return (static_cast<uint64_t>(face) << faceShift) | static_cast<uint64_t>(offset);
	};
	const auto isCenterSlot = [this, &initialOrientations, faceShift, faceMask](uint64_t slot)
	{
		const byte face = static_cast<byte>(slot >> faceShift);
		const uint offset = static_cast<uint>(slot & faceMask);
		const uint memoryRow = offset >> faces[face].BS;
		const uint memoryColumn = offset & (faces[face].MemRowSize - 1);
		uint row;
		uint column;
		switch (initialOrientations[face])
		{
		case 0: row = memoryRow; column = memoryColumn; break;
		case 1: row = R1 - memoryColumn; column = memoryRow; break;
		case 2: row = R1 - memoryRow; column = R1 - memoryColumn; break;
		default: row = memoryColumn; column = R1 - memoryRow; break;
		}
		return row > 0 && row < R1 && column > 0 && column < R1;
	};
	const auto mapPreparedSlot = [this, &encode, faceShift, faceMask](uint64_t slot, const SliceCycle& cycle)
	{
		const byte slotFace = static_cast<byte>(slot >> faceShift);
		const int offset = static_cast<int>(slot & faceMask);
		for (int group = 0; group < 4; ++group)
		{
			if (cycle.face[group] != slotFace) continue;
			const int difference = offset - cycle.base[group];
			const int delta = cycle.delta[group];
			int position;
			if (delta == 1)
			{
				position = difference;
			}
			else if (delta == -1)
			{
				position = -difference;
			}
			else if (delta == static_cast<int>(faces[slotFace].MemRowSize) ||
				delta == -static_cast<int>(faces[slotFace].MemRowSize))
			{
				const uint magnitude = static_cast<uint>(difference < 0 ? -difference : difference);
				const uint stride = faces[slotFace].MemRowSize;
				if ((magnitude & (stride - 1)) != 0) continue;
				const int rowOffset = static_cast<int>(magnitude >> faces[slotFace].BS);
				position = ((difference < 0) != (delta < 0)) ? -rowOffset : rowOffset;
			}
			else
			{
				if (difference % delta != 0) continue;
				position = difference / delta;
			}
			if (position < 0 || static_cast<uint>(position) >= RowSize) continue;
			const int destinationGroup = (group + (cycle.step & 3)) & 3;
			return encode(
				cycle.face[destinationGroup],
				cycle.base[destinationGroup] + position * cycle.delta[destinationGroup]);
		}
		return slot;
	};
	const auto axisLayerForSlot = [this, &moveAxis, faceShift, faceMask](uint64_t slot, int axis, int& layer)
	{
		const byte face = static_cast<byte>(slot >> faceShift);
		const uint offset = static_cast<uint>(slot & faceMask);
		const uint memoryRow = offset >> faces[face].BS;
		const uint memoryColumn = offset & (faces[face].MemRowSize - 1);
		uint r;
		uint c;
		switch (faces[face].orientation)
		{
		case 0: r = memoryRow; c = memoryColumn; break;
		case 1: r = R1 - memoryColumn; c = memoryRow; break;
		case 2: r = R1 - memoryRow; c = R1 - memoryColumn; break;
		default: r = memoryColumn; c = R1 - memoryRow; break;
		}
		if (axis == 0)
		{
			if (face == 0 || face == 4 || face == 5) layer = static_cast<int>(c);
			else if (face == 2) layer = static_cast<int>(R1 - c);
			else return false;
		}
		else if (axis == 1)
		{
			if (face < 4) layer = static_cast<int>(r);
			else return false;
		}
		else
		{
			if (face == 1) layer = static_cast<int>(c);
			else if (face == 5) layer = static_cast<int>(R1 - r);
			else if (face == 3) layer = static_cast<int>(R1 - c);
			else if (face == 4) layer = static_cast<int>(r);
			else return false;
		}
		return true;
	};
	std::vector<uint8_t>& selectedLayers = scratch.selectedLayers;
	std::fill(selectedLayers.begin(), selectedLayers.end(), 0);
	for (uint i = 0; i < count; ++i)
	{
		if (depths[i] > R1) return false;
		selectedLayers[moveIndex(sideFace, depths[i])] = 1;
	}
	const auto mapBatchSlot = [&](uint64_t slot, int batchTurns)
	{
		int layer;
		const int axis = moveAxis(sideFace);
		if (!axisLayerForSlot(slot, axis, layer) || selectedLayers[layer] == 0)
		{
			return slot;
		}
		const uint depth = (sideFace == 1 || sideFace == 2 || sideFace == 4)
			? R1 - static_cast<uint>(layer)
			: static_cast<uint>(layer);
		return mapPreparedSlot(slot, makeCycle(sideFace, depth, batchTurns));
	};
	const auto mapBatch = [&mapBatchSlot](std::vector<uint64_t>& slots, int batchTurns)
	{
		for (uint64_t& slot : slots) slot = mapBatchSlot(slot, batchTurns);
	};
	const auto applyMoveToSlots = [&updateOrientation, &makeCycle, &mapPreparedSlot](
		std::vector<uint64_t>& slots,
		const MoveSpec& move)
	{
		updateOrientation(move.face, move.depth, move.turns);
		const SliceCycle cycle = makeCycle(move.face, move.depth, move.turns);
		for (uint64_t& slot : slots) slot = mapPreparedSlot(slot, cycle);
	};
	std::array<std::array<int, 6>, 3> before{};
	std::array<std::array<int, 6>, 3> after{};
	std::array<SliceCycle, 3> forwardCycles{};
	std::array<SliceCycle, 3> inverseCycles{};
	const auto collectSequenceSupport = [&] (
		const MoveSpec* moves,
		std::size_t moveCount,
		std::vector<uint64_t>& support)
	{
		const std::array<int, 6> initialOrientations = getOrientations();
		support.clear();
		support.reserve(moveCount * static_cast<std::size_t>(RowSize) * 4);
		for (std::size_t i = 0; i < moveCount; ++i)
		{
			const MoveSpec& move = moves[i];
			before[i] = getOrientations();
			updateOrientation(move.face, move.depth, move.turns);
			after[i] = getOrientations();
			forwardCycles[i] = makeCycle(move.face, move.depth, move.turns);
		}

		for (std::size_t i = 0; i < moveCount; ++i)
		{
			setOrientations(after[i]);
			updateOrientation(moves[i].face, moves[i].depth, -moves[i].turns);
			inverseCycles[i] = makeCycle(moves[i].face, moves[i].depth, -moves[i].turns);
			setOrientations(before[i]);
		}

		for (std::size_t moveIndex = 0; moveIndex < moveCount; ++moveIndex)
		{
			const SliceCycle& cycle = forwardCycles[moveIndex];
			for (int group = 0; group < 4; ++group)
			{
				for (uint position = 0; position < RowSize; ++position)
				{
					uint64_t slot = encode(
						cycle.face[group],
						cycle.base[group] + static_cast<int>(position) * cycle.delta[group]);
					for (std::size_t previous = moveIndex; previous > 0; --previous)
					{
						slot = mapPreparedSlot(slot, inverseCycles[previous - 1]);
					}
					// Slice turns preserve piece class, so only center preimages matter here.
					if (!centerOnlyTracking || isCenterSlot(slot))
					{
						support.push_back(slot);
					}
				}
			}
		}
		setOrientations(initialOrientations);
		return support;
	};
	const auto collectConjugateSupport = [&] (
		const MoveSpec& outerMove,
		const MoveSpec& innerMove,
		std::vector<uint64_t>& support)
	{
		const std::array<int, 6> supportOrientations = getOrientations();
		updateOrientation(outerMove.face, outerMove.depth, outerMove.turns);
		const SliceCycle innerCycle = makeCycle(
			innerMove.face, innerMove.depth, innerMove.turns);
		const std::array<int, 6> afterOuter = getOrientations();
		setOrientations(afterOuter);
		updateOrientation(outerMove.face, outerMove.depth, -outerMove.turns);
		const SliceCycle inverseOuterCycle = makeCycle(
			outerMove.face, outerMove.depth, -outerMove.turns);
		setOrientations(supportOrientations);

		support.clear();
		support.reserve(static_cast<std::size_t>(RowSize) * 4);
		for (int group = 0; group < 4; ++group)
		{
			for (uint position = 0; position < RowSize; ++position)
			{
				uint64_t slot = encode(
					innerCycle.face[group],
					innerCycle.base[group] + static_cast<int>(position) * innerCycle.delta[group]);
				slot = mapPreparedSlot(slot, inverseOuterCycle);
				if (!centerOnlyTracking || isCenterSlot(slot)) support.push_back(slot);
			}
		}
	};

	// The commutator is A M A^-1 N. Pull M and N's strip support back to the
	// input state so only slots that can change need to be replayed.
	const MoveSpec turnDestination{destinationFace, 0, 1};
	const MoveSpec undoDestination{destinationFace, 0, -1};
	const MoveSpec turnSide{sideFace, row, turns};
	const MoveSpec undoSide{sideFace, row, -turns};
	const std::array<MoveSpec, 3> middleMoves{turnDestination, turnSide, undoDestination};
	const std::array<MoveSpec, 2> trailingMoves{turnDestination, undoSide};
	const uint32_t supportOrientationCode = getOrientationCode();
	SparseSlotScratch::SupportCacheEntry& supportEntry =
		scratch.supportCache[supportOrientationCode & 3u];
	if (!supportEntry.valid || supportEntry.row != row ||
		supportEntry.orientationCode != supportOrientationCode)
	{
		auto supportStarted = ProfileClock::now();
	collectConjugateSupport(turnDestination, turnSide, supportEntry.middle);
		collectSequenceSupport(trailingMoves.data(), trailingMoves.size(), supportEntry.trailing);
		Profile.centerSupportNs += profileElapsedNs(supportStarted);
		++Profile.supportCacheMisses;
		supportEntry.row = row;
		supportEntry.orientationCode = supportOrientationCode;
		supportEntry.valid = true;
	}
	std::vector<uint64_t>& middleSupport = supportEntry.middle;
	std::vector<uint64_t>& trailingSupport = supportEntry.trailing;

	std::vector<uint64_t>& candidates = scratch.candidates;
	auto candidateStarted = ProfileClock::now();
	candidates.clear();
	candidates.reserve(static_cast<std::size_t>(RowSize) * 20);
	const auto insertCandidate = [&scratch, generation, &hashIndex, &slotKey, &candidates](
		uint64_t slot)
	{
		const uint32_t key = slotKey(slot);
		std::size_t index = hashIndex(key);
		while (scratch.generations[index] == generation)
		{
			if (scratch.keys[index] == key) return true;
			index = (index + 1) & (scratch.keys.size() - 1);
		}
		scratch.generations[index] = generation;
		scratch.keys[index] = key;
		candidates.push_back(slot);
		return true;
	};
	for (uint64_t slot : middleSupport)
	{
		if (!insertCandidate(mapBatchSlot(slot, -turns))) return false;
	}

	std::vector<uint64_t>& trailingPreimage = scratch.trailingPreimage;
	trailingPreimage.assign(trailingSupport.begin(), trailingSupport.end());
	mapBatch(trailingPreimage, turns);
	applyMoveToSlots(trailingPreimage, MoveSpec{destinationFace, 0, 1});
	applyMoveToSlots(trailingPreimage, MoveSpec{sideFace, row, -turns});
	applyMoveToSlots(trailingPreimage, MoveSpec{destinationFace, 0, -1});
	mapBatch(trailingPreimage, -turns);
	setOrientations(initialOrientations);
	for (uint64_t slot : trailingPreimage)
	{
		if (!insertCandidate(slot)) return false;
	}
	Profile.centerCandidateNs += profileElapsedNs(candidateStarted);

	std::vector<uint64_t>& destinations = scratch.destinations;
	auto destinationStarted = ProfileClock::now();
	destinations.assign(candidates.begin(), candidates.end());
	mapBatch(destinations, turns);
	applyMoveToSlots(destinations, turnDestination);
	applyMoveToSlots(destinations, turnSide);
	applyMoveToSlots(destinations, undoDestination);
	mapBatch(destinations, -turns);
	applyMoveToSlots(destinations, turnDestination);
	applyMoveToSlots(destinations, undoSide);
	Profile.centerDestinationNs += profileElapsedNs(destinationStarted);

	// Keep the literal replay path available if the computed sparse support is incomplete.
	auto validationStarted = ProfileClock::now();
	if (!std::all_of(destinations.begin(), destinations.end(), containsSlot))
	{
		setOrientations(initialOrientations);
		return false;
	}
	Profile.centerValidationNs += profileElapsedNs(validationStarted);

	auto dataStarted = ProfileClock::now();
	std::vector<byte>& values = scratch.values;
	values.resize(candidates.size());
	for (std::size_t i = 0; i < candidates.size(); ++i)
	{
		if (centerOnlyTracking)
		{
			if (isCenterSlot(candidates[i]) != isCenterSlot(destinations[i]))
			{
				setOrientations(initialOrientations);
				return false;
			}
			if (!isCenterSlot(candidates[i])) continue;
		}
		const byte face = static_cast<byte>(candidates[i] >> faceShift);
		const uint offset = static_cast<uint>(candidates[i] & faceMask);
		values[i] = faces[face].data[offset];
	}
	for (std::size_t i = 0; i < destinations.size(); ++i)
	{
		if (centerOnlyTracking && !isCenterSlot(candidates[i])) continue;
		const byte face = static_cast<byte>(destinations[i] >> faceShift);
		const uint offset = static_cast<uint>(destinations[i] & faceMask);
		faces[face].data[offset] = values[i];
	}
	Profile.centerDataNs += profileElapsedNs(dataStarted);

	const auto recordMove = [this](byte face, uint depth, int moveTurns)
	{
		if (centerOnlyTracking)
		{
			deferredCenterMoves.push_back({
				static_cast<uint16_t>(depth),
				static_cast<int8_t>(moveTurns),
				face
			});
		}
		CountMoves(1);
		if (moveObserver != nullptr)
		{
			moveObserver(moveObserverContext, face, depth, moveTurns);
		}
	};
	auto recordStarted = ProfileClock::now();
	for (uint i = 0; i < count; ++i) recordMove(sideFace, depths[i], turns);
	recordMove(destinationFace, 0, 1);
	recordMove(sideFace, row, turns);
	recordMove(destinationFace, 0, -1);
	for (uint i = 0; i < count; ++i) recordMove(sideFace, depths[i], -turns);
	recordMove(destinationFace, 0, 1);
	recordMove(sideFace, row, -turns);
	Profile.centerRecordNs += profileElapsedNs(recordStarted);
	return true;
}

//Speed up the processing by eliminating uneeded memory swapping
void Cube::OptomizedMovement(uint* mstack, int stkptr, uint r, byte src, byte dst, int sq, int dq)
{
	byte a, b;
	
	for (uint c = 0; c < stkptr; ++c)
	{
		a = faces[dst].GetRCQ(r, mstack[c], dq);
		faces[dst].SetRCQ(r, mstack[c], dq, dst);
		b = faces[src].GetRCQ(r, mstack[c], sq - 1);
		faces[src].SetRCQ(r, mstack[c], sq - 1, a);
		faces[src].SetRCQ(r, mstack[c], sq, b);
	}

	if (moveObserver == nullptr)
	{
		CountMoves((((uint64)stkptr) << 1) + 5);
	}
}

//Find the correct commuator map
int Cube::FindCommutatorMap(byte src, byte dst)
{
	for (int i = 0; i < 30; i++)
		if (cmap[i][0] == src && cmap[i][1] == dst) return i;
	return 0;
}

#pragma endregion

#pragma region Edges

//Solve the edges for a odd size cube
void Cube::SolveEdgesOdd()
{
	byte c0, c1;
	byte r0, r1;
	byte l0, l1;

	auto mstack = std::make_unique<uint[]>(RowSize);	//Array to store potential edge pairings
	uint mptr;
	bool found;

	//Reset the edge solve states
	memset(EdgeState, 0, 12);

	//Pre check for edges that have flipped center pieces (avoid parity problems)
	for (int de = 0; de < 12; ++de)
	{
		//Move current edge so that its on the right side front face
		SetDestinationEdge(de, true);

		//Fix issue with the right center edge piece being backwards
		GetRightEdgeColors(Mid, r0, r1);

		for (int i = 0; i < 12; i++)
		{
			c0 = EdgeColorMap[2 * i];
			c1 = EdgeColorMap[2 * i + 1];

			if (r0 == c1 && r1 == c0)
			{
				//printf("a %i\n", de);
				Move(D, Mid, 1);
				FlipRightEdge();
				Move(D, Mid, -1);
				UnFlipRightEdge();
			}
		}



		SetDestinationEdge(de, false);
	}


	//For each of the 12 edges
	for (int de = 0; de < 12; ++de)
	{
		//Move current edge so that its on the right side front face
		SetDestinationEdge(de, true);

		//Get the two colors for this edge
		c0 = EdgeColorMap[2 * de];
		c1 = EdgeColorMap[2 * de + 1];

		//Loop through all other edges 
		for (int se = 0; se < 12; ++se)
		{
			//Skip this edge if its already been solved 
			if (EdgeState[se]) continue;

			//Move edge so its on the left side of the front face
			SetSourceEdge(se, true);

			//Fix issue with the right center edge piece being backwards
			GetRightEdgeColors(Mid, r0, r1);
			if (r0 == c1 && r1 == c0 && de < 11)
			{
				//printf("x %i\n", de);
				Move(D, Mid, 1);
				FlipRightEdge();
				Move(D, Mid, -1);
				UnFlipRightEdge();
			}

			do {
				found = false;

				//Step 1a 
				//Find pieces on the left that can be moved to the right
				mptr = 0;
				for (uint r = 1; r < R1; ++r)
				{
					GetLeftEdgeColors(r, l0, l1);
					GetRightEdgeColors(r, r0, r1);

					//Piece exists on the left?
					if ((l0 == c0 && l1 == c1) || (l0 == c1 && l1 == c0))
					{
						//No piece exists on the right?
						if (!((r0 == c0 && r1 == c1) || (r0 == c1 && r1 == c0)))
						{
							if (r != Mid) mstack[mptr++] = r;
						}
					}
				}

				//Step 1b
				//Move pieces from the left to the right
				if (mptr > 0)
				{
					found = true;
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] < Mid)
						{
							Move(D, mstack[i], 1);
							Move(D, R1 - mstack[i], 1);
						}
					}
					FlipRightEdge();
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] < Mid) 	Move(D, mstack[i], -1);
					}
					UnFlipRightEdge();
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] < Mid) 	Move(D, R1 - mstack[i], -1);
					}



					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] >= Mid)
						{
							Move(D, mstack[i], 1);
							Move(D, R1 - mstack[i], 1);
						}
					}
					FlipRightEdge();
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] >= Mid) 	Move(D, mstack[i], -1);
					}
					UnFlipRightEdge();
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] >= Mid) 	Move(D, R1 - mstack[i], -1);
					}

				}

				//Step 2a
				//Find pieces on the left that can be moved to the right
				mptr = 0;
				for (uint r = 1; r < R1; ++r)
				{
					GetLeftEdgeColors(r, l0, l1);
					GetRightEdgeColors(r, r0, r1);

					//Piece exists on the left?
					if ((l0 == c0 && l1 == c1) || (l0 == c1 && l1 == c0))
					{
						//Also a piece exists on the right?
						if (((r0 == c0 && r1 == c1) || (r0 == c1 && r1 == c0)))
						{
							if (r != Mid) mstack[mptr++] = r;
						}
					}
				}

				//Step 2b
				//Move pieces from the left to the right
				if (mptr > 0)
				{
					found = true;
					FlipRightEdge();
					for (uint i = 0; i < mptr; ++i) { Move(D, mstack[i], 1); }
					UnFlipRightEdge();
					for (uint i = 0; i < mptr; ++i) { Move(D, mstack[i], -1); }
				}

				//Step 3
				//Move center edge pieces from left to right
				GetLeftEdgeColors(Mid, l0, l1);
				if (l0 == c0 && l1 == c1)
				{
					FlipLeftEdge();
					MoveCenterEdge(false);
					UnFlipLeftEdge();
				}

				if (l0 == c1 && l1 == c0) MoveCenterEdge(false);

			} while (found);  //Repeat the process if more additional pieces are brought into the edge after moving

			//Move edge back to its original location
			SetSourceEdge(se, false);
		}

		//Fix remaining parity issues for this edge
		for (uint r = 1; r < Mid; ++r)
		{
			GetRightEdgeColors(r, r0, r1);
			if (r0 == c1 && r1 == c0) FixParity(r);
		}

		//Move edge back to the correct face and orientation 
		SetDestinationEdge(de, false);

		//This edge is now solved
		EdgeState[de] = true;
	}

}

//Solve the edges for a even size cube
void Cube::SolveEdgesEven()
{
	byte c0, c1;
	byte r0, r1;
	byte l0, l1;

	auto mstack = std::make_unique<uint[]>(RowSize);	//Array to store potential edge pairings
	uint mptr;
	bool found;

	//Reset the edge solve states
	memset(EdgeState, 0, 12);

	//For each of the 12 edges
	for (int de = 0; de < 12; ++de)
	{
		//Move current edge so that its on the right side front face
		SetDestinationEdge(de, true);

		//Get the two colors for this edge
		c0 = EdgeColorMap[2 * de];
		c1 = EdgeColorMap[2 * de + 1];

		//Loop through all other edges 
		for (int se = 0; se < 12; ++se)
		{
			//Skip this edge if its already been solved 
			if (EdgeState[se]) continue;

			//Move edge so its on the left side of the front face
			SetSourceEdge(se, true);

			do {
				found = false;

				//Step 1a 
				//Find pieces on the left that can be moved to the right
				mptr = 0;
				for (uint r = 1; r < R1; ++r)
				{
					GetLeftEdgeColors(r, l0, l1);
					GetRightEdgeColors(r, r0, r1);

					//Piece exists on the left?
					if ((l0 == c0 && l1 == c1) || (l0 == c1 && l1 == c0))
					{
						//No piece exists on the right?
						if (!((r0 == c0 && r1 == c1) || (r0 == c1 && r1 == c0)))
						{
							mstack[mptr++] = r;
						}
					}
				}

				//Step 1b
				//Move pieces from the left to the right
				if (mptr > 0)
				{
					found = true;
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] < Mid)
						{
							Move(D, mstack[i], 1);
							Move(D, R1 - mstack[i], 1);
						}
					}
					FlipRightEdge();
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] < Mid) 	Move(D, mstack[i], -1);
					}
					UnFlipRightEdge();
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] < Mid) 	Move(D, R1 - mstack[i], -1);
					}



					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] >= Mid)
						{
							Move(D, mstack[i], 1);
							Move(D, R1 - mstack[i], 1);
						}
					}
					FlipRightEdge();
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] >= Mid) 	Move(D, mstack[i], -1);
					}
					UnFlipRightEdge();
					for (uint i = 0; i < mptr; ++i)
					{
						if (mstack[i] >= Mid) 	Move(D, R1 - mstack[i], -1);
					}

				}

				//Step 2a
				//Find pieces on the left that can be moved to the right
				mptr = 0;
				for (uint r = 1; r < R1; ++r)
				{
					GetLeftEdgeColors(r, l0, l1);
					GetRightEdgeColors(r, r0, r1);

					//Piece exists on the left?
					if ((l0 == c0 && l1 == c1) || (l0 == c1 && l1 == c0))
					{
						//Also a piece exists on the right?
						if (((r0 == c0 && r1 == c1) || (r0 == c1 && r1 == c0)))
						{
							mstack[mptr++] = r;
						}
					}
				}

				//Step 2b
				//Move pieces from the left to the right
				if (mptr > 0 && mptr < RowSize)
				{
					found = true;
					FlipRightEdge();
					for (uint i = 0; i < mptr; i++) { Move(D, mstack[i], 1); }
					UnFlipRightEdge();
					for (uint i = 0; i < mptr; i++) { Move(D, mstack[i], -1); }
				}

			} while (found);  //Repeat the process if more additional pieces are brought into the edge after moving

			//Move edge back to its original location
			SetSourceEdge(se, false);
		}

		//Fix remaining parity issues for this edge
		for (uint r = 1; r < Mid; ++r)
		{
			GetRightEdgeColors(r, r0, r1);
			if (r0 == c1 && r1 == c0) FixParity(r);
		}

		//Move edge back to the correct face and orientation 
		SetDestinationEdge(de, false);

		//this edge is now solved
		EdgeState[de] = true;
	}

}

//Flips the F-R edge
void Cube::FlipRightEdge()
{
	Move(R, 0, 1);
	UpdateEdgeRotation(R, 1);
	Move(U, 0, 1);
	UpdateEdgeRotation(U, 1);
	Move(R, 0, -1);
	UpdateEdgeRotation(R, -1);
	Move(F, 0, 1);
	UpdateEdgeRotation(F, 1);
	Move(R, 0, -1);
	UpdateEdgeRotation(R, -1);
	Move(F, 0, -1);
	UpdateEdgeRotation(F, -1);
	Move(R, 0, 1);
	UpdateEdgeRotation(R, 1);
}

//Un-Flips the F-R edge 
void Cube::UnFlipRightEdge()
{
	Move(R, 0, -1);
	UpdateEdgeRotation(R, -1);
	Move(F, 0, 1);
	UpdateEdgeRotation(F, 1);
	Move(R, 0, 1);
	UpdateEdgeRotation(R, 1);
	Move(F, 0, -1);
	UpdateEdgeRotation(F, -1);
	Move(R, 0, 1);
	UpdateEdgeRotation(R, 1);
	Move(U, 0, -1);
	UpdateEdgeRotation(U, -1);
	Move(R, 0, -1);
	UpdateEdgeRotation(R, -1);
}

//Flips the F-L edge
void Cube::FlipLeftEdge()
{
	Move(L, 0, -1);
	UpdateEdgeRotation(L, -1);
	Move(U, 0, -1);
	UpdateEdgeRotation(U, -1);
	Move(L, 0, 1);
	UpdateEdgeRotation(L, 1);
	Move(F, 0, -1);
	UpdateEdgeRotation(F, -1);
	Move(L, 0, 1);
	UpdateEdgeRotation(L, 1);
	Move(F, 0, 1);
	UpdateEdgeRotation(F, 1);
	Move(L, 0, -1);
	UpdateEdgeRotation(L, -1);
}

//Un Flips the F-L edge
void Cube::UnFlipLeftEdge()
{
	Move(L, 0, 1);
	UpdateEdgeRotation(L, 1);
	Move(F, 0, -1);
	UpdateEdgeRotation(F, -1);
	Move(L, 0, -1);
	UpdateEdgeRotation(L, -1);
	Move(F, 0, 1);
	UpdateEdgeRotation(F, 1);
	Move(L, 0, -1);
	UpdateEdgeRotation(L, -1);
	Move(U, 0, 1);
	UpdateEdgeRotation(U, 1);
	Move(L, 0, 1);
	UpdateEdgeRotation(L, 1);
}

//Move the front face center edge from the left side to the right side
void Cube::MoveCenterEdge(bool flipped)
{

	//Find unsolved center edge on the U face 0,1,2,3
	int q = -1;

	if (!EdgeState[6]) q = 1;
	if (!EdgeState[2]) q = 2;
	if (!EdgeState[5]) q = 3;
	if (!EdgeState[10]) q = 0;

	if (q >= 0)
	{
		if (q > 0)	Move(U, 0, -q);

		Move(L, Mid, 2);
		Move(F, 0, 1);
		Move(L, Mid, -1);
		Move(F, 0, 2);
		Move(L, Mid, 1);
		Move(F, 0, 1);
		Move(L, Mid, 2);

		if (q > 0)	Move(U, 0, q);

		return;
	}

	//Find unsolved center edge on the D face 0,1,2,3
	q = -1;

	if (!EdgeState[7]) q = 1;
	if (!EdgeState[0]) q = 2;
	if (!EdgeState[4]) q = 3;
	if (!EdgeState[8]) q = 0;

	if (q >= 0)
	{
		if (q > 0)	Move(D, 0, q);

		Move(L, Mid, 2);
		Move(F, 0, -1);
		Move(L, Mid, 1);
		Move(F, 0, 2);
		Move(L, Mid, -1);
		Move(F, 0, -1);
		Move(L, Mid, 2);

		if (q > 0)	Move(D, 0, -q);

		return;
	}

	if (!flipped)
	{
		Move(B, 0, 1);
		UpdateEdgeRotation(B, 1);
		MoveCenterEdge(true);
		Move(B, 0, -1);
		UpdateEdgeRotation(B, -1);
	}
}

//Get the values of an edge piece on the left side of the F face
void Cube::GetLeftEdgeColors(int row, byte& l0, byte& l1)
{
	l0 = faces[L].GetRC(row, R1);
	l1 = faces[F].GetRC(row, 0);
}

//Get the values of an edge piece on the right side of the F face
void Cube::GetRightEdgeColors(int row, byte& r0, byte& r1)
{
	r0 = faces[F].GetRC(row, R1);
	r1 = faces[R].GetRC(row, 0);
}

//Fixes edge parity on a row (front right edge only)
void Cube::FixParity(int row)
{
	Move(D, row, -1);
	Move(R, 0, 2);
	Move(U, row, 1);
	Move(F, 0, 2);
	Move(U, row, -1);
	Move(F, 0, 2);
	Move(D, row, 2);
	Move(R, 0, 2);
	Move(D, row, 1);
	Move(R, 0, 2);
	Move(D, row, -1);
	Move(R, 0, 2);
	Move(F, 0, 2);
	Move(D, row, 2);
	Move(F, 0, 2);
}

//Prepare an edge to be solved - or put the edge back into place set or !set
void Cube::SetDestinationEdge(int edge, bool set)
{
	if (set)
	{
		switch (edge)
		{
		case 0: //D-B
			Move(D, 0, -1); UpdateEdgeRotation(D, -1);
			Move(R, 0, 1);  UpdateEdgeRotation(R, 1);
			break;
		case 1: //B-L
			Move(B, 0, 2);  UpdateEdgeRotation(B, 2);
			Move(R, 0, 2);  UpdateEdgeRotation(R, 2);
			break;
		case 2://B-U
			Move(B, 0, -1);	 UpdateEdgeRotation(B, -1);
			Move(R, 0, 2); UpdateEdgeRotation(R, 2);
			break;
		case 3://B-R
			Move(R, 0, 2); UpdateEdgeRotation(R, 2);
			break;
		case 4://D-R
			Move(R, 0, 1); UpdateEdgeRotation(R, 1);
			break;
		case 5://U-R
			Move(R, 0, -1); UpdateEdgeRotation(R, -1);
			break;
		case 6://U-L
			Move(U, 0, 2); UpdateEdgeRotation(U, 2);
			Move(R, 0, -1); UpdateEdgeRotation(R, -1);
			break;
		case 7://D-L
			Move(D, 0, 2); UpdateEdgeRotation(D, 2);
			Move(R, 0, 1); UpdateEdgeRotation(R, 1);
			break;
		case 8://F-D
			Move(F, 0, -1); UpdateEdgeRotation(F, -1);
			break;
		case 9://F-R
			break;
		case 10://F-U
			Move(F, 0, 1); UpdateEdgeRotation(F, 1);
			break;
		case 11://F-L
			Move(F, 0, 2); UpdateEdgeRotation(F, 2);
			break;
		}
		return;
	}

	if (!set)
	{
		switch (edge)
		{
		case 0: //D-B
			Move(R, 0, -1); UpdateEdgeRotation(R, -1);
			Move(D, 0, 1); UpdateEdgeRotation(D, 1);
			break;
		case 1: //B-L
			Move(R, 0, 2); UpdateEdgeRotation(R, 2);
			Move(B, 0, 2); UpdateEdgeRotation(B, 2);
			break;
		case 2://B-U
			Move(R, 0, 2); UpdateEdgeRotation(R, 2);
			Move(B, 0, 1); UpdateEdgeRotation(B, 1);
			break;
		case 3://B-R
			Move(R, 0, 2); UpdateEdgeRotation(R, 2);
			break;
		case 4://D-R
			Move(R, 0, -1); UpdateEdgeRotation(R, -1);
			break;
		case 5://U-R
			Move(R, 0, 1); UpdateEdgeRotation(R, 1);
			break;
		case 6://U-L 
			Move(R, 0, 1); UpdateEdgeRotation(R, 1);
			Move(U, 0, 2); UpdateEdgeRotation(U, 2);
			break;
		case 7://D-L
			Move(R, 0, -1); UpdateEdgeRotation(R, -1);
			Move(D, 0, 2); UpdateEdgeRotation(D, 2);
			break;
		case 8://F-D
			Move(F, 0, 1); UpdateEdgeRotation(F, 1);
			break;
		case 9://F-R
			break;
		case 10://F-U
			Move(F, 0, -1); UpdateEdgeRotation(F, -1);
			break;
		case 11://F-L
			Move(F, 0, 2); UpdateEdgeRotation(F, 2);
			break;
		}
	}
}

//Prepare an edge to the source of solved pieces - or put the edge back into place set or !set
void Cube::SetSourceEdge(int edge, bool set)
{
	if (set)
	{
		switch (edge)
		{
		case 0: //D-B
			Move(D, 0, 1);
			UpdateEdgeRotation(D, 1);
			Move(L, 0, -1);
			UpdateEdgeRotation(L, -1);
			break;
		case 1: //B-L
			Move(L, 0, 2);
			UpdateEdgeRotation(L, 2);
			break;
		case 2://B-U
			Move(U, 0, -1);
			UpdateEdgeRotation(U, -1);
			Move(L, 0, 1);
			UpdateEdgeRotation(L, 1);
			break;
		case 3://B-R
			Move(B, 0, 2);
			UpdateEdgeRotation(B, 2);
			Move(L, 0, 2);
			UpdateEdgeRotation(L, 2);
			break;
		case 4://D-R
			Move(D, 0, 2);
			UpdateEdgeRotation(D, 2);
			Move(L, 0, -1);
			UpdateEdgeRotation(L, -1);
			break;
		case 5://U-R
			Move(U, 0, 2);
			UpdateEdgeRotation(U, 2);
			Move(L, 0, 1);
			UpdateEdgeRotation(L, 1);
			break;
		case 6://U-L
			Move(L, 0, 1);
			UpdateEdgeRotation(L, 1);
			break;
		case 7://D-L
			Move(L, 0, -1);
			UpdateEdgeRotation(L, -1);
			break;
		case 8://F-D
			Move(D, 0, -1);
			UpdateEdgeRotation(D, -1);
			Move(L, 0, -1);
			UpdateEdgeRotation(L, -1);
			break;
		case 9://F-R 
			break;
		case 10://F-U
			Move(U, 0, 1);
			UpdateEdgeRotation(U, 1);
			Move(L, 0, 1);
			UpdateEdgeRotation(L, 1);
			break;
		case 11://F-L
			break;
		}
		return;
	}

	if (!set)
	{
		switch (edge)
		{
		case 0: //D-B
			Move(L, 0, 1); UpdateEdgeRotation(L, 1);
			Move(D, 0, -1); UpdateEdgeRotation(D, -1);
			break;
		case 1: //B-L 
			Move(L, 0, 2); UpdateEdgeRotation(L, 2);
			break;
		case 2://B-U
			Move(L, 0, -1); UpdateEdgeRotation(L, -1);
			Move(U, 0, 1); UpdateEdgeRotation(U, 1);
			break;
		case 3://B-R
			Move(L, 0, 2); UpdateEdgeRotation(L, 2);
			Move(B, 0, 2); UpdateEdgeRotation(B, 2);
			break;
		case 4://D-R
			Move(L, 0, 1); UpdateEdgeRotation(L, 1);
			Move(D, 0, 2); UpdateEdgeRotation(D, 2);
			break;
		case 5://U-R
			Move(L, 0, -1); UpdateEdgeRotation(L, -1);
			Move(U, 0, 2); UpdateEdgeRotation(U, 2);
			break;
		case 6://U-L
			Move(L, 0, -1); UpdateEdgeRotation(L, -1);
			break;
		case 7://D-L
			Move(L, 0, 1); UpdateEdgeRotation(L, 1);
			break;
		case 8://F-D
			Move(L, 0, 1); UpdateEdgeRotation(L, 1);
			Move(D, 0, 1); UpdateEdgeRotation(D, 1);
			break;
		case 9://F-R
			break;
		case 10://F-U
			Move(L, 0, -1); UpdateEdgeRotation(L, -1);
			Move(U, 0, -1); UpdateEdgeRotation(U, -1);
			break;
		case 11://F-L
			break;
		}
	}
}

//Keep track of the location of each edge as they are moved around 
//Prevents accidentally disrupting a solved edge
void Cube::UpdateEdgeRotation(byte faceid, int steps)
{
	const byte* e = EdgeRotMap[faceid];

	if (steps > 0)
	{
		for (int i = 0; i < steps; ++i)
		{
			bool tmp = EdgeState[e[3]];

			EdgeState[e[3]] = EdgeState[e[2]];
			EdgeState[e[2]] = EdgeState[e[1]];
			EdgeState[e[1]] = EdgeState[e[0]];
			EdgeState[e[0]] = tmp;
		}
	}

	if (steps < 0)
	{
		for (int i = 0; i < abs(steps); ++i)
		{
			bool tmp = EdgeState[e[0]];
			EdgeState[e[0]] = EdgeState[e[1]];
			EdgeState[e[1]] = EdgeState[e[2]];
			EdgeState[e[2]] = EdgeState[e[3]];
			EdgeState[e[3]] = tmp;
		}
	}

}

#pragma endregion

#pragma region Corners

void Cube::SolveCorners()
{
	int pos = 0;

	//Solve the U face corners
	for (int i = 0; i < 4; ++i)
	{
		pos = FindCorner(i);

		switch (pos)
		{
		case 0:
			Move(L, 0, 1);
			Move(D, 0, 1);
			Move(L, 0, -1);
			break;
		case 1:
			Move(L, 0, -1);
			Move(D, 0, 2);
			Move(L, 0, 1);
			break;
		case 2:
			Move(R, 0, 1);
			Move(D, 0, 1);
			Move(R, 0, -1);
			Move(D, 0, 2);
			break;
		case 3:
			Move(R, 0, -1);
			Move(D, 0, -1);
			Move(R, 0, 1);
			Move(D, 0, 1);
			break;
		case 4:
			Move(D, 0, 2);
			break;
		case 5:
			Move(D, 0, 1);
			break;
		case 6:
			break;
		case 7:
			Move(D, 0, -1);
			break;
		}

		pos = FindCorner(i);

		while (!(pos == 3 && faces[U].GetRC(0, R1) == U))
		{
			Move(R, 0, -1);
			Move(D, 0, -1);
			Move(R, 0, 1);
			Move(D, 0, 1);
			pos = FindCorner(i);
		}

		if (i < 3) Move(U, 0, -1);

	}

	//Temporarily move the U face corners to the D face
	Move(L, 0, 2);
	Move(R, 0, 2);


	//Solve the D face corners

	//Put one corner in a known position
	pos = FindCorner(4);
	if (pos == 0) Move(U, 0, -1);
	if (pos == 1) Move(U, 0, 2);
	if (pos == 2) Move(U, 0, 1);

	int c[3];

	//The remaining corners can end up in 6 different configurations
	c[FindCorner(5)] = 5;
	c[FindCorner(6)] = 6;
	c[FindCorner(7)] = 7;

	//Solve each configuration 

	if (c[0] == 5 && c[1] == 6 && c[2] == 7)
	{
		Move(U, 0, 1);
	}

	if (c[0] == 5 && c[1] == 7 && c[2] == 6)
	{
		Move(U, 0, 1);
		FlipCorners();
		FlipCorners();
		Move(U, 0, -1);
	}

	if (c[0] == 6 && c[1] == 5 && c[2] == 7)
	{
		Move(U, 0, 2);
		FlipCorners();
		FlipCorners();
		Move(U, 0, 2);
	}

	if (c[0] == 6 && c[1] == 7 && c[2] == 5)
	{
		FlipCorners();
		FlipCorners();
		Move(U, 0, 1);
	}

	if (c[0] == 7 && c[1] == 5 && c[2] == 6)
	{
		FlipCorners();
		Move(U, 0, 1);
	}

	if (c[0] == 7 && c[1] == 6 && c[2] == 5)
	{
		FlipCorners();
		Move(U, 0, -1);
		FlipCorners();
		Move(U, 0, -1);
	}

	//Force all of the D face colors in the same direction
	for (int i = 0; i < 4; ++i)
	{

		while (faces[U].GetRC(0, R1) != D)
		{
			Move(R, 0, -1);
			Move(D, 0, -1);
			Move(R, 0, 1);
			Move(D, 0, 1);
		}
		Move(U, 0, 1);
	}

	//Push the D corners to the D face and bring the U face corners up
	Move(L, 0, 2);
	Move(R, 0, 2);

	Stage++;
}

//Rotate 3 corners on the U face
void Cube::FlipCorners()
{
	Move(U, 0, 1);
	Move(R, 0, 1);
	Move(U, 0, -1);
	Move(L, 0, -1);
	Move(U, 0, 1);
	Move(R, 0, -1);
	Move(U, 0, -1);
	Move(L, 0, 1);
}

//Gets the 3 face colors of a corner
void Cube::GetCorner(int cr, byte& c0, byte& c1, byte& c2)
{
	switch (cr)
	{
	case 0:
		c0 = faces[U].GetRC(0, 0);
		c1 = faces[F].GetRC(R1, 0);
		c2 = faces[L].GetRC(R1, R1);
		return;
	case 1:
		c0 = faces[U].GetRC(R1, 0);
		c1 = faces[L].GetRC(R1, 0);
		c2 = faces[B].GetRC(R1, R1);
		return;
	case 2:
		c0 = faces[U].GetRC(R1, R1);
		c1 = faces[R].GetRC(R1, R1);
		c2 = faces[B].GetRC(R1, 0);
		return;
	case 3:
		c0 = faces[U].GetRC(0, R1);
		c1 = faces[F].GetRC(R1, R1);
		c2 = faces[R].GetRC(R1, 0);
		return;
	case 4:
		c0 = faces[D].GetRC(0, 0);
		c1 = faces[L].GetRC(0, 0);
		c2 = faces[B].GetRC(0, R1);
		return;
	case 5:
		c0 = faces[D].GetRC(R1, 0);
		c1 = faces[F].GetRC(0, 0);
		c2 = faces[L].GetRC(0, R1);
		return;
	case 6:
		c0 = faces[D].GetRC(R1, R1);
		c1 = faces[F].GetRC(0, R1);
		c2 = faces[R].GetRC(0, 0);
		return;
	case 7:
		c0 = faces[D].GetRC(0, R1);
		c1 = faces[R].GetRC(0, R1);
		c2 = faces[B].GetRC(0, 0);
		return;

	}
}

//Returns true if the corner in position cr has these three colors
bool Cube::IsCorner(int cr, byte c0, byte c1, byte c2)
{
	byte b0, b1, b2;

	GetCorner(cr, b0, b1, b2);

	return	(c0 == b0 || c0 == b1 || c0 == b2) &&
		(c1 == b0 || c1 == b1 || c1 == b2) &&
		(c2 == b0 || c2 == b1 || c2 == b2);

}

//Finds the position of corner cr
int Cube::FindCorner(int cr)
{
	for (int i = 0; i < 8; ++i)
	{
		if (IsCorner(i, corners[cr][0], corners[cr][1], corners[cr][2])) return i;
	}

	return -1;
}

#pragma endregion

#pragma region Cube State

void Cube::SaveCubeState()
{
	if (!SaveEnabled) return;

	printf("Saving cube state\n");

	//Keep track of total hours of processing
	Hours += CurrentProcessDuration();

	printf("Total duration = %.3f hours\n", Hours);

	std::ofstream out("cubestate.bin", std::ios::out | std::ios::binary);
	out.write((char*)this, sizeof(Cube));
	out.flush();
	out.close();

	for (int i = 0; i < 6; ++i) faces[i].SaveFaceState();

	printf("Done saving cube state\n");

	//Reset process timer
	ProcessStartTime = std::chrono::high_resolution_clock::now();
}

void Cube::LoadCubeState()
{
	printf("Loading cube from file\n");

	std::ifstream in("cubestate.bin", std::ios::in | std::ios::binary);
	if (!in.is_open())
	{
		printf("Failed to load cube state\n");
		return;
	}

	in.read(reinterpret_cast<char*>(this), sizeof(Cube));
	in.close();

	faces = new Face[6];
	for (byte b = 0; b < 6; ++b)
	{
		faces[b].LoadFaceState(b);
	}

	printf("Done loading cube\n");

}

//Calculate the number of physical pieces 
uint64 Cube::PieceCount()
{
	if (RowSize <= 1) return 1;
	uint64 result = (uint64)RowSize; //size of a face
	result *= result;
	result *= 6;	// 6 faces
	result -= 16;	// Corner pieces were counted 3 times
	result -= ((uint64)RowSize - (uint64)2) * 12; //Edge pieces were counted 2 times
	return result;
}

void Cube::PrintStats()
{
	printf("\n");
	printf("Cube Size : %i\n", RowSize);
	printf("Total Tiles : %llu\n", ((uint64)RowSize * (uint64)RowSize * 6));
	printf("Total Pieces : %llu\n", PieceCount());
	printf("Total Moves : %llu\n", MoveCount);
	printf("Moves per piece : %f\n", (double)MoveCount / (double)PieceCount());

	if (Hours < 1.0)
	{
		double Minutes = Hours * 60.0;
		if (Minutes < 2.0)
		{
			double Seconds = Minutes * 60.0;
			printf("Total Seconds : %.7f\n", Seconds);
		}
		else
		{
			printf("Total Minutes : %.7f\n", Minutes);
		}
	}
	else
	{
		printf("Total Hours : %.7f\n", Hours);
	}


	if (SaveEnabled)
	{
		printf("Stage : %i\n", Stage);
		printf("Quadrant : %i\n", QState);
		printf("Itteration : %i\n\n", Itteration);
	}

	if (IsCubeSolved())
	{
		printf("Cube is solved!\n");
	}
	else
	{
		printf("Cube is NOT solved!\n");
	}
	printf("\n");
}

//Returns true if all faces are in the solved state
bool Cube::IsCubeSolved()
{
	for (int i = 0; i < 6; ++i)
	{
		if (!faces[i].IsFaceSolved()) return false;
	}

	return true;
}

#pragma endregion

void Cube::Reset()
{
	// printf("RESET\n");
	MoveCount = 0;
	MoveCounter = 0;
	FrameNumber = 0;
	Hours = 0.0;
	centerOnlyTracking = false;
	deferredCenterMoves.clear();
	centerTrackingInitialOrientations.fill(0);
	memset(EdgeState, 0, 12);
	Profile = {};
	Stage = 0;			//stage of the solve (used for recovering from a restart)
	QState = 0;			//current quadrant being solved
	Itteration = 0;		//itteration of the current stage 
	ProcessStartTime = std::chrono::high_resolution_clock::now(); //Reset process timer
}

Cube::Cube(int size)
{
	IsEven = false;
	Mid = 0;
	R1 = 0;
	RowSize = 0;
	faces = nullptr;
	SaveEnabled = false;
	Reset();
	Initalize(size);
}

Cube::Cube()
{
	//use this constructor when reloading the cube state
	IsEven = false;
	Mid = 0;
	R1 = 0;
	RowSize = 0;
	faces = nullptr;
	SaveEnabled = false;
	Reset();
}

Cube::~Cube()
{
	//Cleanup
	if (faces != nullptr) delete[] faces;
}
