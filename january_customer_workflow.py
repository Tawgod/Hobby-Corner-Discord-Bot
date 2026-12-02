"""Unmounted Bot-side workflow adapters. All ports require shared owner admission."""
import re


def snowflake(value):
    if type(value) is int:
        value = str(value)
    if (type(value) is not str or not re.fullmatch(r'[1-9][0-9]{16,19}', value)
            or (len(value) == 20 and value > '18446744073709551615')):
        raise ValueError('Invalid Discord identifier')
    return value


def ref(value):
    if type(value) is not str or not value or len(value) > 256:
        raise ValueError('Invalid reference')
    return value


async def private_link_command(interaction, *, guild_id, admit_self, link_proposal):
    """Future /link-account handler. SDK interaction only; no typed customer data.

    admit_self is an uncommissioned Security bridge, not a proof issuer here.
    It returns an admitted context and proofRef, or a safe pending state.
    No registration, verification challenge, account write or notification.
    """
    await interaction.response.defer(ephemeral=True, thinking=True)
    message = 'Account verification is unavailable. Store staff can assist privately.'
    try:
        actual_guild = snowflake(interaction.guild_id)
        if type(guild_id) is not str or actual_guild != guild_id or interaction.user.bot is not False:
            raise ValueError('Invalid interaction')
        user_id = snowflake(interaction.user.id)
        admission = await admit_self(interaction, {'guildId': actual_guild,
            'discordUserId': user_id, 'interactionRef': snowflake(interaction.id)})
        if admission.get('state') == 'pending-registration':
            message = 'Your registration requires private verification. Please contact store staff to continue.'
        elif admission.get('state') == 'pending-verification':
            message = 'Account verification is pending. No account has been linked by this request.'
        elif admission.get('state') == 'proof-ready':
            proof = ref(admission['proofRef'])
            result = await link_proposal({'context': admission['context'], 'request': {'proofRef': proof}})
            if (result.get('applyAllowed') is False and result.get('proofRef') == proof
                    and result.get('method') == 'self' and result.get('orderId') is None
                    and result.get('discordUserId') == user_id
                    and result.get('state') in ('preserve', 'proposed')):
                message = 'Account verification review completed. This request did not change any account links.'
    except Exception:
        pass
    await interaction.followup.send(message, ephemeral=True)


async def order_intake_preview(*, context, interaction_ref, order_ref, lookup):
    """Internal only; caller supplies trusted current shared order-intake context."""
    fallback = {'state': 'unavailable', 'customerId': None, 'manualOrderPathAvailable': True}
    try:
        result = await lookup({'context': context, 'request': {
            'interactionRef': ref(interaction_ref), 'orderRef': ref(order_ref)}})
        if result.get('createAllowed') is not False or result.get('sendAllowed') is not False:
            return fallback
        state = result.get('state')
        if state == 'linked':
            return {'state': state, 'customerId': ref(result['customerId']), 'manualOrderPathAvailable': True}
        if state in ('review', 'unlinked') and result.get('customerId') is None:
            return {'state': state, 'customerId': None, 'manualOrderPathAvailable': True}
    except Exception:
        pass
    return fallback


async def staff_link_preview(*, context, proof_ref, order_id, link_proposal):
    """Internal approved staff-order proof; never accept a typed Discord identity."""
    try:
        proof = ref(proof_ref)
        result = await link_proposal({'context': context, 'request': {'proofRef': proof}})
        if (result.get('applyAllowed') is False and result.get('proofRef') == proof
                and result.get('method') == 'staff-order' and result.get('orderId') == ref(order_id)
                and result.get('state') in ('preserve', 'proposed')):
            return {'state': result['state'], 'applyAllowed': False}
    except Exception:
        pass
    return {'state': 'review', 'applyAllowed': False}


async def test_notification_preview(*, context, tool, event, read_settings,
                                    resolve_preview, verify_destination, confirm_current):
    """Consume Admin's canonical resolver, never a local resolver or send path.

    No normal recipient or message input, no delivery or queue completion.
    Ports must supply approved shared authority and independent current proof.
    """
    denied = {'status': 'UNAVAILABLE', 'sendAllowed': False}
    try:
        snapshot = await read_settings(context, tool, event)
        if snapshot.get('mode') != 'test':
            return denied
        revision = ref(snapshot['revision'])
        result = await resolve_preview({'snapshot': snapshot, 'tool': tool,
            'event': event, 'expectedRevision': revision})
        if (result.get('status') != 'PREVIEW_ONLY' or result.get('sendAllowed') is not False
                or result.get('settingsRevision') != revision):
            return denied
        if await verify_destination(context, tool, event, result) is not True:
            return denied
        if await confirm_current(context, tool, event, revision) is not True:
            return denied
        return {'status': 'PREVIEW_ONLY', 'sendAllowed': False, 'settingsRevision': revision,
                'destination': result['destination'], 'payload': result['payload']}
    except Exception:
        return denied
