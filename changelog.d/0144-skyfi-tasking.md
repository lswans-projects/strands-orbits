### Added

SkyFi tasking through its MCP server. A quote calls `skyfi_validate_tasking_order` and does not charge. An order calls `skyfi_place_tasking_order` only after the imagery desk's typed approval, and delivers with `S3_SERVICE_ACCOUNT` into the pipeline bucket prefix. The order includes a STAC item the GeoNeMo register step can read. No bucket keys are sent.
