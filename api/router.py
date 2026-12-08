"""Central router — includes all sub-routers."""
from fastapi import APIRouter
from api import probe, browse, video, audio, merge, thumbnail, system, denoise, extract_audio, sound_layer, cleanup, concat, loop_ba, live, library, jobs, finishing, kaggle_upscale

router = APIRouter()

router.include_router(probe.router)
router.include_router(browse.router)
router.include_router(video.router)
router.include_router(audio.router)
router.include_router(merge.router)
router.include_router(thumbnail.router)
router.include_router(system.router)
router.include_router(denoise.router)
router.include_router(extract_audio.router)
router.include_router(sound_layer.router)
router.include_router(cleanup.router)
router.include_router(concat.router)
router.include_router(loop_ba.router)
router.include_router(live.router)
router.include_router(library.router)
router.include_router(jobs.router)
router.include_router(finishing.router)
router.include_router(kaggle_upscale.router)


