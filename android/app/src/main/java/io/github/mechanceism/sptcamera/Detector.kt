package io.github.mechanceism.sptcamera

import org.json.JSONArray
import org.json.JSONObject
import org.opencv.core.CvType
import org.opencv.core.Mat
import org.opencv.core.Rect
import org.opencv.core.Size
import org.opencv.objdetect.ArucoDetector
import org.opencv.objdetect.CharucoBoard
import org.opencv.objdetect.CharucoDetector
import org.opencv.objdetect.DetectorParameters
import org.opencv.objdetect.Objdetect

/**
 * A ChArUco board, defined exactly like spt/boards.py on the PC: squares across x and
 * y, square and marker size in mm, marker IDs from `firstId` upwards.
 */
data class BoardSpec(val name: String, val squaresX: Int, val squaresY: Int, val squareMm: Float, val markerMm: Float, val firstId: Int) {
    val markerCount: Int get() = squaresX * squaresY / 2
    val ids: IntRange get() = firstId until firstId + markerCount

    fun json(): JSONObject = JSONObject().put("name", name).put("squares_x", squaresX).put("squares_y", squaresY)
        .put("square_mm", squareMm.toDouble()).put("marker_mm", markerMm.toDouble()).put("first_id", firstId)

    companion object {
        // Same as spt/boards.py (REFERENCE, TARGET, PROBE).
        val DEFAULTS = listOf(
            BoardSpec("reference", 7, 5, 30f, 22f, 0),
            BoardSpec("target", 5, 4, 25f, 18f, 20),
            BoardSpec("probe", 4, 8, 15f, 10.5f, 40),
        )

        fun fromJson(o: JSONObject) = BoardSpec(
            o.getString("name"), o.getInt("squares_x"), o.getInt("squares_y"),
            o.getDouble("square_mm").toFloat(), o.getDouble("marker_mm").toFloat(), o.getInt("first_id"),
        )
    }
}

/**
 * How hard to work. `aruco3` finds markers on a reduced image and refines them at full
 * resolution; `minMarkerPx` (smallest marker side to look for, in pixels) sets how much
 * it may reduce. `maxFps` caps detections per lens per second (heat and battery).
 *
 * `roi`: once markers are found, look only in a box around them (`roiMargin` x their
 * extent on each side), and search the whole frame again every `fullEveryS` seconds
 * or as soon as a marker goes missing. Corners are still refined at full resolution.
 *
 * `cameraFps`: the rate the camera itself runs at (0 = automatic: the lowest supported
 * rate of at least 1.5 x `maxFps` and 15). The sensor and image processor work for
 * every frame, used or not, so running at 30 fps for 10 detections wastes power.
 */
data class DetectorConfig(
    val maxFps: Double = 10.0,
    val aruco3: Boolean = true,
    val minMarkerPx: Double = 40.0,
    val searchFps: Double = 2.0, // rate for a lens that has seen no marker for a second
    val roi: Boolean = true,
    val fullEveryS: Double = 1.0,
    val roiMargin: Double = 0.5,
    val cameraFps: Double = 0.0,
) {
    fun json(): JSONObject = JSONObject().put("max_fps", maxFps).put("aruco3", aruco3).put("min_marker_px", minMarkerPx)
        .put("search_fps", searchFps).put("roi", roi).put("full_every_s", fullEveryS).put("roi_margin", roiMargin)
        .put("camera_fps", cameraFps)

    fun with(o: JSONObject) = DetectorConfig(
        o.optDouble("max_fps", maxFps), o.optBoolean("aruco3", aruco3), o.optDouble("min_marker_px", minMarkerPx),
        o.optDouble("search_fps", searchFps), o.optBoolean("roi", roi), o.optDouble("full_every_s", fullEveryS),
        o.optDouble("roi_margin", roiMargin), o.optDouble("camera_fps", cameraFps),
    )

    /** Camera frame rate wanted (see [cameraFps]). */
    fun wantedCameraFps(): Double = if (cameraFps > 0) cameraFps else maxOf(15.0, 1.5 * maxFps)
}

/** What one frame shows: every marker (refined corners) and the ChArUco corners per board. */
class Detections(
    val markerIds: IntArray,
    val markerCorners: List<FloatArray>, // 8 floats per marker: x0 y0 .. x3 y3 (TL, TR, BR, BL)
    val boards: Map<String, Pair<IntArray, FloatArray>>, // name -> (corner ids, x y per corner)
    val detectMs: Double,
    val roi: IntArray? = null, // x, y, width, height searched; null = the whole frame
) {
    fun json(): JSONObject {
        val markers = JSONArray()
        for (i in markerIds.indices) {
            markers.put(JSONObject().put("id", markerIds[i]).put("c", JSONArray(markerCorners[i].map { round(it.toDouble(), 3) })))
        }
        val b = JSONObject()
        for ((name, v) in boards) {
            b.put(name, JSONObject().put("ids", JSONArray(v.first.toList())).put("c", JSONArray(v.second.map { round(it.toDouble(), 3) })))
        }
        return JSONObject().put("markers", markers).put("boards", b).put("detect_ms", round(detectMs, 1))
            .put("roi", roi?.let { JSONArray(it.toList()) } ?: JSONObject.NULL)
    }
}

/**
 * Detects ArUco markers (DICT_5X5_250, sub-pixel corners) and ChArUco board corners in a
 * grayscale image. One marker pass serves every board. Not thread-safe: use one
 * Detector per thread.
 */
class Detector(boards: List<BoardSpec>, private val config: DetectorConfig = DetectorConfig()) {
    // DICT_5X5_250: its first 100 markers are DICT_5X5_100 (boards 0-55, prisms 60-83),
    // and loose reference markers use IDs 100-249.
    private val dictionary = Objdetect.getPredefinedDictionary(Objdetect.DICT_5X5_250)
    private val params = DetectorParameters().apply {
        set_cornerRefinementMethod(Objdetect.CORNER_REFINE_SUBPIX)
        set_useAruco3Detection(config.aruco3)
    }
    private val markerDetector = ArucoDetector(dictionary, params)
    private var ratioSet = -1f // ArUco3 ratio the detector was last set to
    // Tracking (see DetectorConfig.roi): box around the last markers (x0, y0, x1, y1),
    // how many there were, their smallest side, and when the whole frame was last searched.
    private var box: IntArray? = null
    private var lastCount = 0
    private var smallestSide = 0.0
    private var lastFullNs = 0L
    private val boardDetectors = boards.map { spec ->
        val ids = Mat(spec.markerCount, 1, CvType.CV_32S).apply { put(0, 0, spec.ids.toList().toIntArray()) }
        val board = CharucoBoard(Size(spec.squaresX.toDouble(), spec.squaresY.toDouble()), spec.squareMm, spec.markerMm, dictionary, ids)
        Triple(spec, CharucoDetector(board), spec.ids)
    }

    /** The part of the frame to search, or null for all of it (see DetectorConfig.roi). */
    private fun searchBox(w: Int, h: Int, now: Long): Rect? {
        val b = box ?: return null
        if (!config.roi || now - lastFullNs >= (config.fullEveryS * 1e9).toLong()) return null
        val m = maxOf(config.roiMargin * maxOf(b[2] - b[0], b[3] - b[1]), 0.03 * maxOf(w, h))
        val x0 = (b[0] - m).toInt().coerceAtLeast(0)
        val y0 = (b[1] - m).toInt().coerceAtLeast(0)
        val x1 = (b[2] + m).toInt().coerceAtMost(w)
        val y1 = (b[3] + m).toInt().coerceAtMost(h)
        if (x1 <= x0 || y1 <= y0 || (x1 - x0).toDouble() * (y1 - y0) > 0.6 * w * h) return null
        return Rect(x0, y0, x1 - x0, y1 - y0)
    }

    fun detect(gray: Mat): Detections {
        val t0 = System.nanoTime()
        val roi = searchBox(gray.cols(), gray.rows(), t0)
        val img = if (roi != null) gray.submat(roi) else gray
        val ox = roi?.x?.toFloat() ?: 0f
        val oy = roi?.y?.toFloat() ?: 0f
        if (config.aruco3) {
            // ArUco3 works on an image reduced so the smallest wanted marker is ~32 px.
            // Inside a tracking box the markers' own size sets that (with room to shrink).
            val minPx = if (roi != null && smallestSide > 0) maxOf(config.minMarkerPx, 0.5 * smallestSide) else config.minMarkerPx
            val ratio = (minPx / maxOf(img.cols(), img.rows())).coerceAtMost(1.0).toFloat()
            if (kotlin.math.abs(ratio - ratioSet) > 0.002f) {
                params.set_minMarkerLengthRatioOriginalImg(ratio)
                markerDetector.setDetectorParameters(params)
                ratioSet = ratio
            }
        }
        val corners = ArrayList<Mat>()
        val idsMat = Mat()
        markerDetector.detectMarkers(img, corners, idsMat)
        // OpenCV 5's Java binding returns the IDs as one row (1 x n), so count elements,
        // not rows. Keep IDs and corners paired even if the two ever disagree.
        val n = minOf(idsMat.total().toInt(), corners.size)
        val ids = IntArray(idsMat.total().toInt())
        if (ids.isNotEmpty()) idsMat.get(0, 0, ids)
        // Corners in full-frame pixels.
        val flat = corners.take(n).map { m ->
            FloatArray(8).also { m.get(0, 0, it); for (k in 0 until 4) { it[2 * k] += ox; it[2 * k + 1] += oy } }
        }
        trackFrom(flat, full = roi == null, now = t0)
        val boards = HashMap<String, Pair<IntArray, FloatArray>>()
        for ((spec, detector, range) in boardDetectors) {
            val pick = (0 until n).filter { ids[it] in range }
            if (pick.size < 2) continue
            // The board's corners are interpolated and refined on the full frame.
            val subCorners = ArrayList<Mat>(pick.map { k -> Mat(1, 4, CvType.CV_32FC2).apply { put(0, 0, flat[k]) } })
            val subIds = Mat(pick.size, 1, CvType.CV_32S).apply { put(0, 0, pick.map { ids[it] }.toIntArray()) }
            val chCorners = Mat()
            val chIds = Mat()
            detector.detectBoard(gray, chCorners, chIds, subCorners, subIds)
            val k = minOf(chIds.total().toInt(), chCorners.total().toInt())
            if (k > 0) {
                val cid = IntArray(chIds.total().toInt()).also { chIds.get(0, 0, it) }
                val cxy = FloatArray(2 * chCorners.total().toInt()).also { chCorners.get(0, 0, it) }
                boards[spec.name] = cid.copyOf(k) to cxy.copyOf(2 * k)
            }
            subIds.release(); chCorners.release(); chIds.release()
            subCorners.forEach { it.release() }
        }
        idsMat.release()
        corners.forEach { it.release() }
        if (roi != null) img.release()
        val box = roi?.let { intArrayOf(it.x, it.y, it.width, it.height) }
        return Detections(ids.copyOf(n), flat, boards, (System.nanoTime() - t0) / 1e6, box)
    }

    /** Update the tracking box from this frame's markers (full-frame pixels). */
    private fun trackFrom(flat: List<FloatArray>, full: Boolean, now: Long) {
        if (full) lastFullNs = now
        // A marker went missing inside the box: search the whole frame next time.
        if (!full && flat.size < lastCount) lastFullNs = 0L
        lastCount = flat.size
        if (flat.isEmpty()) { box = null; smallestSide = 0.0; return }
        var x0 = Float.MAX_VALUE; var y0 = Float.MAX_VALUE; var x1 = -Float.MAX_VALUE; var y1 = -Float.MAX_VALUE
        var smallest = Double.MAX_VALUE
        for (c in flat) {
            for (k in 0 until 4) {
                x0 = minOf(x0, c[2 * k]); x1 = maxOf(x1, c[2 * k]); y0 = minOf(y0, c[2 * k + 1]); y1 = maxOf(y1, c[2 * k + 1])
                val j = (k + 1) % 4
                smallest = minOf(smallest, kotlin.math.hypot((c[2 * j] - c[2 * k]).toDouble(), (c[2 * j + 1] - c[2 * k + 1]).toDouble()))
            }
        }
        box = intArrayOf(x0.toInt(), y0.toInt(), kotlin.math.ceil(x1).toInt(), kotlin.math.ceil(y1).toInt())
        smallestSide = smallest
    }
}
