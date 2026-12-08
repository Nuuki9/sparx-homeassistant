"""Open the existing connection form from a stale-data Repair."""

from homeassistant.components.repairs import FlowType, RepairsFlow


class SparxConnectionRepairFlow(RepairsFlow):
    async def async_step_init(self, user_input=None):
        result = await self.hass.config_entries.options.async_init(self.data["entry_id"])
        # Keep the issue until a complete sync confirms recovery. Opening or
        # cancelling the configuration form does not resolve the stale data.
        return self.async_abort(reason="configure", next_flow=(FlowType.OPTIONS_FLOW, result["flow_id"]))


async def async_create_fix_flow(hass, issue_id, data):
    return SparxConnectionRepairFlow()
