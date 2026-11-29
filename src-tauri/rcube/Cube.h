#pragma once

#include <chrono>
#include <array>
#include "Face.h"
#include "CubeViewer.h"
#include <cstdint>
#include <memory>
#include <string>
#include <vector>

typedef unsigned long long uint64;

struct CubeSolveCancelled {};
using CubeMoveObserver = void (*)(void*, byte, uint, int);
using CubeProgressObserver = void (*)(void*, double);
using CubeCancellationCheck = bool (*)(void*);

struct CubeSolveProfile
{
	uint64_t alignNs = 0;
	uint64_t centerNs = 0;
	uint64_t centerScanNs = 0;
	uint64_t centerSparseNs = 0;
	uint64_t centerSupportNs = 0;
	uint64_t centerCandidateNs = 0;
	uint64_t centerDestinationNs = 0;
	uint64_t centerValidationNs = 0;
	uint64_t centerDataNs = 0;
	uint64_t centerRecordNs = 0;
	uint64_t deferredReplayNs = 0;
	uint64_t cornerNs = 0;
	uint64_t edgeNs = 0;
	uint64_t sparseCalls = 0;
	uint64_t supportCacheMisses = 0;
	uint64_t deferredMoveCount = 0;
};

class Cube
{
	struct SparseSlotScratch
	{
		struct SupportCacheEntry
		{
			uint row = 0;
			uint32_t orientationCode = 0;
			bool valid = false;
			std::vector<uint64_t> middle;
			std::vector<uint64_t> trailing;
		};
		std::array<SupportCacheEntry, 4> supportCache;
		std::vector<uint32_t> keys;
		std::vector<uint32_t> generations;
		std::vector<uint8_t> selectedLayers;
		std::vector<uint64_t> middleSupport;
		std::vector<uint64_t> trailingSupport;
		std::vector<uint64_t> trailingPreimage;
		std::vector<uint64_t> candidates;
		std::vector<uint64_t> destinations;
		std::vector<byte> values;
		uint32_t generation = 0;
	};
	struct DeferredMove
	{
		uint16_t depth;
		int8_t turns;
		byte face;
	};

	const byte F = 0x00;	//Front
	const byte R = 0x01;	//Right
	const byte B = 0x02;	//Back
	const byte L = 0x03;	//Left
	const byte U = 0x04;	//Up
	const byte D = 0x05;	//Down

	uint R1;		//Rowsize - 1
	uint Mid;		//Midpoint 
	bool IsEven;	//Is this an even layered cube

	int Stage;		//stage of the solve (used for recovering from a restart)
	int QState;		//current quadrant being solved
	uint Itteration;//itteration of the current stage 
	bool EdgeState[12];//Current solve state of each egde
	CubeMoveObserver moveObserver = nullptr;
	void* moveObserverContext = nullptr;
	CubeProgressObserver progressObserver = nullptr;
	void* progressObserverContext = nullptr;
	CubeCancellationCheck cancellationCheck = nullptr;
	void* cancellationContext = nullptr;
	bool centerOnlyTracking = false;
	bool fastCenterReplay = false;
	int centerReplayPass = 0;
	std::array<int, 6> centerTrackingInitialOrientations{};
	std::array<std::vector<byte>, 6> centerTrackingInitialFaceData;
	std::vector<DeferredMove> deferredCenterMoves;
	int lastReportedProgressTenths = -1;
	static constexpr uint64 ProgressReportMoveInterval = 64;

	inline void RotateX(uint c, int step);
	inline void RotateY(uint c, int step);
	inline void RotateZ(uint c, int step);
	void PrintMoveProgress(double estimatedProgress);
	double EstimatedSolveProgress();
	void ReportSolveProgress();
	void StartCenterOnlyTracking();
	void FlushDeferredCenterMoves();
	bool CentersSolved() const;
	uint64 CenterMismatchCount() const;
	void MoveNonCenters(byte face, uint depth, int turns);
	inline void CountMoves(uint64 moves);
	void MoveCenterSlices(byte face, const uint* depths, uint count, int turns, int* positionScratch);
	bool MoveCenterCommutatorSparse(
		byte sideFace,
		const uint* depths,
		uint count,
		int turns,
		byte destinationFace,
		uint row,
		SparseSlotScratch& scratch);
	
	const static byte cmap[30][6];		//Parameters for center commutators 
	const static byte EdgeColorMap[24];	//Pairs of edge colors
	const static byte corners[8][3];	//Corner color definitions
	const static byte EdgeRotMap[6][4];	//Edge rotation map 
public:

#pragma region Stats and Info

	std::chrono::high_resolution_clock::time_point ProcessStartTime;

	uint64 MoveCount;	//Total number of moves made ( rotations of 2 or 3 are counted as 1 )
	double Hours;		//Total processing hours

	inline double CurrentProcessDuration();

	uint64 PieceCount();	//Number of physical pieces in a cube

	int FrameNumber;	//Number to use when exporting a frame
	uint64 MoveCounter;	//Last reported move interval
	int MovesPerFrame;	//Number of moves per exported frame
	CubeSolveProfile Profile;


#pragma endregion

	uint RowSize;	//size of cube side
	
	Face *faces;	//array of 6 faces

	bool SaveEnabled;	//allow saving the cube state

	void Initalize(uint rsize);

	void Cleanup();

	void SetMoveObserver(CubeMoveObserver observer, void* context);
	void SetProgressObserver(CubeProgressObserver observer, void* context);
	void SetCancellationObserver(CubeCancellationCheck observer, void* context);
	void SetFastCenterReplay(bool enabled);

	inline void ExportFrame();

	inline void Move(byte f, int d, int q);

	void Reset();

	void Scramble(int);

	void Solve();	

#pragma region Solving Centers
	
	void SolveCenters();

	void AlignTrueCenters();

	bool IsOpposite(byte src, byte dst);

	void PushCenterPieces(byte src, byte dst, byte color);
	void RecordCenterCommutator(byte sideFace, const uint* depths, uint count, int turns, byte destinationFace, uint row);

	void OptomizedMovement(uint* mstack, int stkptr, uint r, byte src, byte dst, int sq, int dq);

	int FindCommutatorMap(byte src, byte dst);

#pragma endregion

#pragma region Solving Edges

	void SolveEdgesOdd();

	void SolveEdgesEven();

	void FlipRightEdge();

	void UnFlipRightEdge();

	void FlipLeftEdge();

	void UnFlipLeftEdge();

	void MoveCenterEdge(bool flipped);

	void GetLeftEdgeColors(int row, byte & l1, byte & l2);

	void GetRightEdgeColors(int row, byte & l1, byte & l2);

	void FixParity(int row);

	void SetDestinationEdge(int e, bool set);
	
	void SetSourceEdge(int edge, bool set);

	void UpdateEdgeRotation(byte faceid, int steps);

#pragma endregion	

#pragma region Solving Corners
	void SolveCorners();

	void FlipCorners();

	void GetCorner(int cr, byte & c0, byte & c1, byte & c2);

	bool IsCorner(int cr, byte c0, byte c1, byte c2);

	int FindCorner(int cr);
#pragma endregion

#pragma region Cube State

	void SaveCubeState();
	void LoadCubeState();
	void PrintStats();

	bool IsCubeSolved();

#pragma endregion

	Cube(int);
	Cube();
	~Cube();
};

inline void Cube::ExportFrame()
{
	std::string name = std::to_string(FrameNumber);
	for (byte i = 0; i < 6; i++)
	{
		std::string filename = "face" + std::to_string(i) + "//F" + std::to_string(i) + "_" + std::string(6 - name.length(), '0') + name + ".png";
		std::cout << filename << std::endl;
		CubeViewer::ExportFaceDiagram(faces[i], filename, 1000, false);
	}
	FrameNumber++;
}

inline void Cube::CountMoves(const uint64 moves)
{
	const uint64 previousMoveCount = MoveCount;
	MoveCount += moves;
	if (progressObserver != nullptr &&
		MoveCount / ProgressReportMoveInterval != previousMoveCount / ProgressReportMoveInterval)
	{
		ReportSolveProgress();
	}

	if (MovesPerFrame <= 0)
	{
		return;
	}

	const uint64 movesPerFrame = static_cast<uint64>(MovesPerFrame);
	const uint64 previousInterval = previousMoveCount / movesPerFrame;
	const uint64 currentInterval = MoveCount / movesPerFrame;

	if (currentInterval > previousInterval && currentInterval > MoveCounter)
	{
		MoveCounter = currentInterval;
		PrintMoveProgress(EstimatedSolveProgress());
		//ExportFrame();
	}
}

//Rotates a Face at Depth d by q steps
inline void Cube::Move(const byte face, const  int depth, const int q)
{
	if (centerOnlyTracking)
	{
		if (depth != 0 && depth != static_cast<int>(R1))
		{
			FlushDeferredCenterMoves();
		}
		else
		{
			CountMoves(1);
			if (moveObserver != nullptr)
			{
				moveObserver(moveObserverContext, face, static_cast<uint>(depth), q);
			}
			deferredCenterMoves.push_back({
				static_cast<uint16_t>(depth),
				static_cast<int8_t>(q),
				face
			});
			switch (face)
			{
			case 0:
				if (depth == 0) faces[0].RotatefaceCW(q);
				if (depth == static_cast<int>(R1)) faces[2].RotatefaceCW(-q);
				return;
			case 1:
				if (depth == 0) faces[1].RotatefaceCW(q);
				if (depth == static_cast<int>(R1)) faces[3].RotatefaceCW(-q);
				return;
			case 2:
				if (depth == 0) faces[2].RotatefaceCW(q);
				if (depth == static_cast<int>(R1)) faces[0].RotatefaceCW(-q);
				return;
			case 3:
				if (depth == 0) faces[3].RotatefaceCW(q);
				if (depth == static_cast<int>(R1)) faces[1].RotatefaceCW(-q);
				return;
			case 4:
				if (depth == 0) faces[4].RotatefaceCW(q);
				if (depth == static_cast<int>(R1)) faces[5].RotatefaceCW(-q);
				return;
			case 5:
				if (depth == 0) faces[5].RotatefaceCW(q);
				if (depth == static_cast<int>(R1)) faces[4].RotatefaceCW(-q);
				return;
			}
			return;
		}
	}

	//Keep track of move counts
	CountMoves(1);
	if (moveObserver != nullptr)
	{
		moveObserver(moveObserverContext, face, static_cast<uint>(depth), q);
	}

	switch (face)
	{
	case 0: //F
		RotateZ(depth, q);
		return;
	case 1: //R
		RotateX(R1 - depth, q);
		return;
	case 2: //B
		RotateZ(R1 - depth, -q);
		return;
	case 3: //L
		RotateX(depth, -q);
		return;
	case 4: //U
		RotateY(R1 - depth, -q);
		return;
	case 5: //D
		RotateY(depth, q);
		return;
	}
}

//Rotates a slice in the Y-Z plane (Left and Right faces) by (1,2,3,-1,-2,-3)
inline void Cube::RotateX(const uint index, const int step)
{
	if (index == 0)  faces[3].RotatefaceCW(-step);
	if (index == R1) faces[1].RotatefaceCW(step);

	byte b[4];
	byte* f0, * f4, * f2, * f5;
	uint p0, p4, p2, p5;
	int d0, d4, d2, d5;
	int i0, i1, i2, i3;

	f0 = faces[0].data;
	f4 = faces[4].data;
	f2 = faces[2].data;
	f5 = faces[5].data;

	p0 = faces[0].GetPos(0, index);
	p4 = faces[4].GetPos(0, index);
	p2 = faces[2].GetPos(R1, R1 - index);
	p5 = faces[5].GetPos(0, index);

	d0 = faces[0].GetDelta(3);
	d4 = faces[4].GetDelta(3);
	d2 = faces[2].GetDelta(1);
	d5 = faces[5].GetDelta(3);

	i0 = (0 - (step & 3)) & 3;
	i1 = (1 - (step & 3)) & 3;
	i2 = (2 - (step & 3)) & 3;
	i3 = (3 - (step & 3)) & 3;

	uint i = 0;

	while (i < RowSize)
	{
		b[0] = f0[p0];
		b[1] = f4[p4];
		b[2] = f2[p2];
		b[3] = f5[p5];

		f0[p0] = b[i0];
		f4[p4] = b[i1];
		f2[p2] = b[i2];
		f5[p5] = b[i3];

		p0 += d0;
		p4 += d4;
		p2 += d2;
		p5 += d5;

		i++;
	}

}

//Rotates a slice in the X-Y plane  (Top and Bottom faces) by (1,2,3,-1,-2,-3)
inline void Cube::RotateY(const uint index, const int step)
{
	if (index == 0)  faces[5].RotatefaceCW(step);
	if (index == R1) faces[4].RotatefaceCW(-step);

	byte b[4];
	byte* f0, * f1, * f2, * f3;
	uint p0, p1, p2, p3;
	int d0, d1, d2, d3;
	int i0, i1, i2, i3;

	f0 = faces[0].data;
	f1 = faces[1].data;
	f2 = faces[2].data;
	f3 = faces[3].data;

	p0 = faces[0].GetPos(index, 0);
	p1 = faces[1].GetPos(index, 0);
	p2 = faces[2].GetPos(index, 0);
	p3 = faces[3].GetPos(index, 0);

	d0 = faces[0].GetDelta(0);
	d1 = faces[1].GetDelta(0);
	d2 = faces[2].GetDelta(0);
	d3 = faces[3].GetDelta(0);

	i0 = (0 - (step & 3)) & 3;
	i1 = (1 - (step & 3)) & 3;
	i2 = (2 - (step & 3)) & 3;
	i3 = (3 - (step & 3)) & 3;

	uint i = 0;

	while (i < RowSize)
	{
		b[0] = f0[p0];
		b[1] = f1[p1];
		b[2] = f2[p2];
		b[3] = f3[p3];

		f0[p0] = b[i0];
		f1[p1] = b[i1];
		f2[p2] = b[i2];
		f3[p3] = b[i3];

		p0 += d0;
		p1 += d1;
		p2 += d2;
		p3 += d3;

		i++;
	}

}

//Rotates a slice in the X-Z plane (Front and Back) by (1,2,3,-1,-2,-3)
inline void Cube::RotateZ(const uint index, const int step)
{
	if (index == 0)  faces[0].RotatefaceCW(step);
	if (index == R1) faces[2].RotatefaceCW(-step);

	byte b[4];
	byte* f1, * f5, * f3, * f4;
	uint p1, p5, p3, p4;
	int d1, d5, d3, d4;
	int i0, i1, i2, i3;

	f1 = faces[1].data;
	f5 = faces[5].data;
	f3 = faces[3].data;
	f4 = faces[4].data;

	p1 = faces[1].GetPos(0, index);
	p5 = faces[5].GetPos(R1 - index, 0);
	p3 = faces[3].GetPos(R1, R1 - index);
	p4 = faces[4].GetPos(index, R1);

	d1 = faces[1].GetDelta(3);
	d5 = faces[5].GetDelta(0);
	d3 = faces[3].GetDelta(1);
	d4 = faces[4].GetDelta(2);

	i0 = (0 - (step & 3)) & 3;
	i1 = (1 - (step & 3)) & 3;
	i2 = (2 - (step & 3)) & 3;
	i3 = (3 - (step & 3)) & 3;

	uint i = 0;

	while (i < RowSize)
	{
		b[0] = f1[p1];
		b[1] = f5[p5];
		b[2] = f3[p3];
		b[3] = f4[p4];

		f1[p1] = b[i0];
		f5[p5] = b[i1];
		f3[p3] = b[i2];
		f4[p4] = b[i3];

		p1 += d1;
		p5 += d5;
		p3 += d3;
		p4 += d4;

		i++;
	}

}


//Returns the total number of hours since solve was started or restarted
inline double Cube::CurrentProcessDuration()
{

	std::chrono::duration<double, std::ratio<3600>> ProcessTime = std::chrono::duration_cast<std::chrono::duration<double>>(std::chrono::high_resolution_clock::now() - ProcessStartTime);
	
	return ProcessTime.count();

}
