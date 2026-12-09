"""Open Sparx settings or source IMAP reauthentication from a health Repair."""

from homeassistant.components.repairs import FlowType, RepairsFlow
from homeassistant.config_entries import SOURCE_REAUTH


class SparxConnectionRepairFlow(RepairsFlow):
    async def async_step_init(self, user_input=None):
        source = self.hass.config_entries.async_get_entry(self.data.get("imap_entry_id", ""))
        if self.data.get("reauth") and source is not None:
            result = await self.hass.config_entries.flow.async_init(
                source.domain,
                context={"source": SOURCE_REAUTH, "entry_id": source.entry_id},
                data=dict(source.data),
            )
            if result.get("flow_id"):
                return self.async_abort(
                    reason="configure", next_flow=(FlowType.CONFIG_FLOW, result["flow_id"])
                )
        result = await self.hass.config_entries.options.async_init(self.data["entry_id"])
        # Keep the issue until its health conditions recover. Opening or
        # cancelling the configuration form does not resolve the problem.
        return self.async_abort(reason="configure", next_flow=(FlowType.OPTIONS_FLOW, result["flow_id"]))


async def async_create_fix_flow(hass, issue_id, data):
    return SparxConnectionRepairFlow()
